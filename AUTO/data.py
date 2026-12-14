import html
import os
import re
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
import pymysql
import requests


def load_env_file() -> None:
    candidates = [
        Path(__file__).resolve().parent / ".env",
        Path.cwd() / ".env",
    ]
    for env_path in candidates:
        if env_path.is_file():
            for raw_line in env_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val


load_env_file()

DB_CONFIG = {
    "host": os.getenv("MYSQL_HOST", "100.70.195.74"),
    "port": int(os.getenv("MYSQL_PORT", "3306")),
    "user": os.getenv("MYSQL_USER", "root"),
    "password": os.getenv("MYSQL_PASSWORD", "crossy-word-mysql-pass"),
    "database": os.getenv("MYSQL_DB", "crossy-word-mysql_db"),
    "cursorclass": pymysql.cursors.DictCursor,
}

SMTP_CONFIG = {
    "host": os.getenv("SMTP_HOST", "smtp.gmail.com"),
    "port": int(os.getenv("SMTP_PORT", "587")),
    "user": os.getenv("SMTP_USER", ""),
    "password": os.getenv("SMTP_PASSWORD", ""),
    "to_email": os.getenv("DIGEST_TO_EMAIL", "shamsrary@gmail.com"),
}


def classify_answer_type(answer: str) -> str:
    cleaned = answer.strip()
    if cleaned.lower() in {"true", "false"}:
        return "Boolean"
    words = cleaned.split()
    if len(words) == 1 and re.fullmatch(r"[A-Z0-9\-+/]{2,}", cleaned):
        return "Acronym/Identifier"
    if len(words) == 1:
        return "Single Term"
    return "Multi-Word Phrase"


def fetch_dictionary_note(answer: str) -> str | None:
    word = answer.strip().lower()
    if len(word.split()) != 1 or not re.fullmatch(r"[a-z]{3,}", word):
        return None
    try:
        resp = requests.get(
            f"https://api.dictionaryapi.dev/api/v2/entries/en/{word}",
            timeout=5,
        )
        if resp.status_code != 200:
            return None
        entries = resp.json()
        if not isinstance(entries, list) or not entries:
            return None
        meanings = entries[0].get("meanings") or []
        for meaning in meanings:
            defs = meaning.get("definitions") or []
            if defs and defs[0].get("definition"):
                pos = meaning.get("partOfSpeech", "term")
                defn = defs[0]["definition"].strip()
                return f"Dict ({pos}): {defn}"
    except requests.RequestException:
        return None
    return None


def build_context(prompt: str, answer: str, difficulty: str) -> str:
    ans_type = classify_answer_type(answer)
    ans_words = len(answer.split())
    ans_chars = len(answer)
    q_words = len(prompt.split())

    parts = [
        f"Diff: {difficulty}",
        f"Type: {ans_type}",
        f"Q/A words: {q_words}/{ans_words} ({ans_chars} chars)",
    ]

    if ans_type == "Boolean":
        parts.append("True/False verification item")
    elif ans_type == "Acronym/Identifier":
        parts.append(f"Technical code/term: {answer}")
    else:
        dict_note = fetch_dictionary_note(answer)
        if dict_note:
            parts.append(dict_note)

    return " | ".join(parts)


def validate_items(raw_results: list[dict]) -> list[dict]:
    if not isinstance(raw_results, list):
        raise ValueError("OpenTDB 'results' must be a list.")

    items = []
    seen_prompts = set()
    for row in raw_results:
        if not isinstance(row, dict):
            continue
        raw_q = row.get("question")
        raw_a = row.get("correct_answer")
        if not isinstance(raw_q, str) or not isinstance(raw_a, str):
            continue

        prompt = " ".join(html.unescape(raw_q).split()).strip()
        answer = " ".join(html.unescape(raw_a).split()).strip()
        difficulty = str(row.get("difficulty", "medium")).strip().lower() or "medium"

        if not prompt or not answer:
            continue
        dedup_key = prompt.lower()
        if dedup_key in seen_prompts:
            continue
        seen_prompts.add(dedup_key)

        items.append({
            "prompt": prompt,
            "answer": answer,
            "difficulty": difficulty,
            "answer_type": classify_answer_type(answer),
            "question_word_count": len(prompt.split()),
            "answer_word_count": len(answer.split()),
            "answer_char_count": len(answer),
            "context": build_context(prompt, answer, difficulty),
        })

    if not items:
        raise RuntimeError("No valid CS questions remained after cleaning and validation.")
    return items


def fetch_cs_questions(amount: int = 5) -> list[dict]:
    if amount < 1 or amount > 50:
        raise ValueError("amount must be between 1 and 50.")

    resp = requests.get(
        "https://opentdb.com/api.php",
        params={"amount": amount, "category": 18},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()

    response_code = data.get("response_code")
    if response_code != 0:
        raise RuntimeError(f"OpenTDB returned non-zero response_code={response_code}")

    return validate_items(data.get("results", []))


def save_to_crossy_db(conn, creator_id: int, title: str, items: list[dict]) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO Puzzles (creator_id, group_id, title, visibility)
            VALUES (%s, NULL, %s, 'private')
            """,
            (creator_id, title),
        )
        puzzle_id = cur.lastrowid

        for item in items:
            cur.execute(
                "SELECT question_id FROM Questions WHERE LOWER(prompt) = LOWER(%s) LIMIT 1",
                (item["prompt"],),
            )
            existing = cur.fetchone()
            if existing:
                question_id = existing["question_id"]
            else:
                cur.execute(
                    """
                    INSERT INTO Questions (creator_id, prompt, answer)
                    VALUES (%s, %s, %s)
                    """,
                    (creator_id, item["prompt"], item["answer"]),
                )
                question_id = cur.lastrowid

            cur.execute(
                """
                INSERT IGNORE INTO Puzzle_Questions (puzzle_id, question_id)
                VALUES (%s, %s)
                """,
                (puzzle_id, question_id),
            )

    conn.commit()
    return puzzle_id


def build_html_digest(title: str, puzzle_id: int, items: list[dict]) -> str:
    total_q_words = sum(i["question_word_count"] for i in items)
    total_a_words = sum(i["answer_word_count"] for i in items)

    rows_html = ""
    for idx, item in enumerate(items, start=1):
        rows_html += f"""
        <tr>
          <td style="padding:8px;border:1px solid #ddd;">{idx}</td>
          <td style="padding:8px;border:1px solid #ddd;">{html.escape(item['prompt'])}</td>
          <td style="padding:8px;border:1px solid #ddd;"><strong>{html.escape(item['answer'])}</strong></td>
          <td style="padding:8px;border:1px solid #ddd;">{item['answer_word_count']}</td>
          <td style="padding:8px;border:1px solid #ddd;">{html.escape(item['context'])}</td>
        </tr>
        """

    return f"""
    <html>
      <body style="font-family:Arial,sans-serif;line-height:1.5;">
        <h2>{html.escape(title)} (Puzzle #{puzzle_id})</h2>
        <p>
          Total terms: <strong>{len(items)}</strong> |
          Question words: <strong>{total_q_words}</strong> |
          Answer words: <strong>{total_a_words}</strong>
        </p>
        <table style="border-collapse:collapse;width:100%;">
          <thead>
            <tr style="background:#f4f4f4;text-align:left;">
              <th style="padding:8px;border:1px solid #ddd;">#</th>
              <th style="padding:8px;border:1px solid #ddd;">Question / Term</th>
              <th style="padding:8px;border:1px solid #ddd;">Answer</th>
              <th style="padding:8px;border:1px solid #ddd;">Ans Words</th>
              <th style="padding:8px;border:1px solid #ddd;">Context</th>
            </tr>
          </thead>
          <tbody>{rows_html}</tbody>
        </table>
      </body>
    </html>
    """


def send_html_email(subject: str, html_body: str) -> tuple[bool, str]:
    if not SMTP_CONFIG["user"] or not SMTP_CONFIG["password"]:
        return False, "missing_smtp_credentials"

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = SMTP_CONFIG["user"]
    msg["To"] = SMTP_CONFIG["to_email"]
    msg.attach(MIMEText(html_body, "html"))

    try:
        with smtplib.SMTP(SMTP_CONFIG["host"], SMTP_CONFIG["port"], timeout=20) as server:
            server.starttls()
            server.login(SMTP_CONFIG["user"], SMTP_CONFIG["password"])
            server.sendmail(SMTP_CONFIG["user"], [SMTP_CONFIG["to_email"]], msg.as_string())
        return True, "sent"
    except smtplib.SMTPException as exc:
        return False, f"smtp_error:{type(exc).__name__}"


def main():
    items = fetch_cs_questions(amount=5)
    title = "CS Daily Flashcard Digest"

    conn = pymysql.connect(**DB_CONFIG)
    try:
        puzzle_id = save_to_crossy_db(conn, creator_id=1, title=title, items=items)
        html_body = build_html_digest(title, puzzle_id, items)
        sent, status = send_html_email(f"{title} — {len(items)} Items", html_body)

        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO Email_Digests (user_id, puzzle_id, recipient_email, subject)
                VALUES (%s, %s, %s, %s)
                """,
                (1, puzzle_id, SMTP_CONFIG["to_email"], f"{title} ({status})"),
            )
        conn.commit()
        print(f"Inserted puzzle_id={puzzle_id} with {len(items)} questions. Email sent={sent} ({status}).")
        if not sent:
            print(html_body)
    finally:
        conn.close()


if __name__ == "__main__":
    main()