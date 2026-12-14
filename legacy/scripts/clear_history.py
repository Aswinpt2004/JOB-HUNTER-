"""
Clean History Data Script
Clears all outreach records, applications, status history, ledgers, runs, logs,
and generated output resumes/packets so that outreach and drafting start completely fresh.
Preserves canonical jobs, companies, and settings.
"""

import sqlite3
import shutil
from pathlib import Path

DB_PATH = Path("data/jobpilot.db")
OUTPUT_DIR = Path("output")


def clear_history():
    if not DB_PATH.exists():
        print(f"Database not found at {DB_PATH}")
        return

    print(f"Connecting to {DB_PATH}...")
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # Disable foreign keys temporarily during truncate
    cursor.execute("PRAGMA foreign_keys = OFF;")

    tables_to_clear = [
        "outreach",
        "applications",
        "status_history",
        "contact_ledger",
        "company_ledger",
        "company_outreach",
        "runs",
        "logs",
        "llm_budget",
        "llm_calls",
        "llm_usage",
        "llm_cache",
        "raw_jobs"
    ]

    cleared_counts = {}
    for table in tables_to_clear:
        try:
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            cnt = cursor.fetchone()[0]
            cursor.execute(f"DELETE FROM {table};")
            cleared_counts[table] = cnt
        except sqlite3.OperationalError as e:
            # Table might not exist in some versions
            cleared_counts[table] = f"skipped ({e})"

    # Reset sqlite_sequence for auto-increment counters
    for table in tables_to_clear:
        try:
            cursor.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
        except Exception:
            pass

    conn.commit()
    cursor.execute("PRAGMA foreign_keys = ON;")
    cursor.execute("VACUUM;")
    conn.commit()
    conn.close()

    print("\nDatabase tables cleared:")
    for t, cnt in cleared_counts.items():
        print(f"  - {t}: {cnt} rows deleted")

    # Clear output folder (resumes and packets)
    resumes_dir = OUTPUT_DIR / "resumes"
    packets_dir = OUTPUT_DIR / "packets"

    resumes_cleared = 0
    if resumes_dir.exists():
        for p in resumes_dir.iterdir():
            if p.is_file() and p.name != ".gitkeep":
                p.unlink()
                resumes_cleared += 1

    packets_cleared = 0
    if packets_dir.exists():
        for p in packets_dir.iterdir():
            if p.is_file() and p.name != ".gitkeep":
                p.unlink()
                packets_cleared += 1

    print(f"\nOutput files cleared:")
    print(f"  - output/resumes: {resumes_cleared} files removed")
    print(f"  - output/packets: {packets_cleared} files removed")
    print("\nClean slate ready! All history data removed successfully.")


if __name__ == "__main__":
    clear_history()

