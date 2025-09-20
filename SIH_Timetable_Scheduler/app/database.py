import mysql.connector
import pandas as pd

def get_db_connection():
    conn = mysql.connector.connect(
        host="localhost",
        user="root",
        password="1234",   # change this
        database="timetable_db"
    )
    return conn

def save_config(key, value, department):
    conn = get_db_connection()
    cursor = conn.cursor()

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS timetable_config_{department.lower()} (
            id INT AUTO_INCREMENT PRIMARY KEY,
            config_key VARCHAR(100) UNIQUE,
            config_value VARCHAR(255)
        )
    """)

    cursor.execute(f"""
        INSERT INTO timetable_config_{department.lower()} (config_key, config_value)
        VALUES (%s, %s)
        ON DUPLICATE KEY UPDATE config_value = VALUES(config_value)
    """, (key, str(value)))

    conn.commit()
    cursor.close()
    conn.close()

import pandas as pd
def build_teacher_subject_map(department):
    """
    Parse Teachers table (teachers_raw_<dept>) and create teacher_subject_map_<dept>
    with TeacherID → SubjectCode rows.
    """
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)

    t_table = f"teachers_raw_{department.lower()}"
    map_table = f"teacher_subject_map_{department.lower()}"

    # create mapping table if not exists
    cur.execute(f"""
        CREATE TABLE IF NOT EXISTS {map_table} (
            id INT AUTO_INCREMENT PRIMARY KEY,
            TeacherID VARCHAR(100),
            SubjectCode VARCHAR(100)
        )
    """)
    cur.execute(f"TRUNCATE TABLE {map_table}")

    import pandas as pd
    df = pd.read_sql(f"SELECT * FROM {t_table}", conn)

    # find TeacherID column
    tid_col = next((c for c in df.columns if "teacher" in c.lower()), None)
    subs_col = next((c for c in df.columns if "subject" in c.lower()), None)

    for _, r in df.iterrows():
        teacher_id = str(r.get(tid_col) or "").strip()
        subs = str(r.get(subs_col) or "")
        if not teacher_id or not subs:
            continue
        parts = [p.strip() for p in subs.replace(";", ",").split(",") if p.strip()]
        for sub in parts:
            cur.execute(f"INSERT INTO {map_table} (TeacherID, SubjectCode) VALUES (%s,%s)", (teacher_id, sub))

    conn.commit()
    cur.close()
    conn.close()


def fetch_all_data(department):
    """
    Return dict with DataFrames:
      'teachers', 'subjects', 'rooms', 'teacher_subject_map', 'config'
    """
    conn = get_db_connection()
    dept = department.lower()

    def safe_read(tbl):
        try:
            return pd.read_sql(f"SELECT * FROM {tbl}", conn)
        except Exception:
            return pd.DataFrame()

    teachers = safe_read(f"teachers_raw_{dept}")
    subjects = safe_read(f"subjects_raw_{dept}")
    rooms = safe_read(f"rooms_raw_{dept}")
    tsm = safe_read(f"teacher_subject_map_{dept}")

    # load config (days_per_week, periods_per_day, num_batches, etc.)
    config = {}
    try:
        cur = conn.cursor(dictionary=True)
        cur.execute(f"SELECT config_key, config_value FROM timetable_config_{dept}")
        rows = cur.fetchall()
        config = {r["config_key"]: r["config_value"] for r in rows}
        cur.close()
    except Exception:
        config = {}

    conn.close()
    return {"teachers": teachers, "subjects": subjects, "rooms": rooms,
            "teacher_subject_map": tsm, "config": config}
