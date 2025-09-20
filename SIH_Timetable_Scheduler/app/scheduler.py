# app/scheduler.py
import os
import time
import math
import random
import json
import pandas as pd
from collections import Counter
from app.database import get_db_connection, fetch_all_data

CONFIG_FOLDER = "configs"
OUT_DIR = "data"
os.makedirs(CONFIG_FOLDER, exist_ok=True)
os.makedirs(OUT_DIR, exist_ok=True)

def split_hours(total):
    lec = math.floor(total * 0.6)
    lab = math.floor(total * 0.3)
    tut = total - lec - lab
    return max(0, lec), max(0, lab), max(0, tut)

def find_column(df, candidates):
    if df is None or df.empty:
        return None
    cols = {c.lower(): c for c in df.columns}
    for cand in candidates:
        if cand.lower() in cols:
            return cols[cand.lower()]
    for cand in candidates:
        for c in df.columns:
            if cand.lower() in c.lower():
                return c
    return None

def ensure_table():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS timetable_assignments (
        id INT AUTO_INCREMENT PRIMARY KEY,
        department VARCHAR(64),
        class_name VARCHAR(128),
        day VARCHAR(8),
        slot INT,
        subject VARCHAR(255),
        subject_type VARCHAR(64),
        teacher VARCHAR(255),
        room VARCHAR(255)
    )""")
    conn.commit()
    cur.close()
    conn.close()

def load_existing_busy():
    conn = get_db_connection()
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT day, slot, LOWER(teacher) AS teacher, LOWER(room) AS room FROM timetable_assignments")
        rows = cur.fetchall()
    except Exception:
        rows = []
    cur.close()
    conn.close()
    tbusy, rbusy = set(), set()
    for r in rows:
        try:
            tbusy.add((r["day"], int(r["slot"]), r["teacher"]))
            rbusy.add((r["day"], int(r["slot"]), r["room"]))
        except Exception:
            continue
    return tbusy, rbusy

def generate_timetable(department, timeout_seconds=120):
    start = time.time()
    dept = department.lower()
    ensure_table()

    data = fetch_all_data(dept)
    teachers_df = data.get("teachers", pd.DataFrame())
    subjects_df = data.get("subjects", pd.DataFrame())
    rooms_df = data.get("rooms", pd.DataFrame())
    tsm_df = data.get("teacher_subject_map", pd.DataFrame())
    config = data.get("config", {})

    days_per_week = int(config.get("days_per_week", 5))
    periods_per_day = int(config.get("periods_per_day", 6))
    num_batches = int(config.get("num_batches", 1))

    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][:days_per_week]
    periods = [f"P{p}" for p in range(1, periods_per_day + 1)]

    if subjects_df.empty or rooms_df.empty or teachers_df.empty:
        return {"status": "error", "message": "Missing input data (teachers, subjects, or rooms)."}

    sel_path = os.path.join(CONFIG_FOLDER, f"subject_selection_{dept}.json")
    if not os.path.exists(sel_path):
        return {"status": "error", "message": "No subject selection found. Please select subjects first."}
    with open(sel_path, "r", encoding="utf-8") as fh:
        try:
            subject_selection = json.load(fh)
        except Exception as e:
            return {"status": "error", "message": f"Failed to read subject selection: {e}"}

    batches = [f"{dept.upper()}-{i}" for i in range(1, num_batches + 1)]
    batch_sessions = {b: [] for b in batches}

    sub_code_col = find_column(subjects_df, ["SubjectCode", "Code"])
    sub_name_col = find_column(subjects_df, ["SubjectName", "Name"])

    for scode, details in subject_selection.items():
        sname = details.get("name", scode)
        for stype in ("Lecture", "Lab", "Tutorial"):
            hours = int(details.get(stype, 0) or 0)
            if hours <= 0:
                continue
            for b in batches:
                batch_sessions[b] += [{"subject_code": scode, "subject_name": sname, "type": stype}] * hours

    teacher_id_col = find_column(teachers_df, ["TeacherID", "ID", "TID"])
    teacher_name_col = find_column(teachers_df, ["TeacherName", "Name"])
    if teacher_id_col:
        teacher_list = teachers_df[teacher_id_col].dropna().astype(str).tolist()
    elif teacher_name_col:
        teacher_list = teachers_df[teacher_name_col].dropna().astype(str).tolist()
    else:
        teacher_list = []

    total_sessions = sum(len(v) for v in batch_sessions.values())
    per_teacher_max = max(10, math.ceil(total_sessions / max(1, len(teacher_list)))) if teacher_list else 9999
    teacher_load = Counter()
    mem_teacher_busy, mem_room_busy = load_existing_busy()

    sub_teacher_map = {}
    if not tsm_df.empty:
        sc_col = find_column(tsm_df, ["SubjectCode", "Subject"])
        tid_col = find_column(tsm_df, ["TeacherID", "Teacher"])
        for idx, row in tsm_df.iterrows():
            sc = str(row.get(sc_col, "")).strip().lower() if sc_col else ""
            tid = str(row.get(tid_col, "")).strip() if tid_col else ""
            if sc and tid:
                sub_teacher_map.setdefault(sc, []).append(tid)

    room_id_col = find_column(rooms_df, ["RoomID", "Room", "ID"])
    if not room_id_col:
        return {"status": "error", "message": "No room id column found in rooms data."}
    room_ids = rooms_df[room_id_col].astype(str).tolist()
    type_col = find_column(rooms_df, ["RoomType", "Type"])
    room_types = {str(r.get(room_id_col)): str(r.get(type_col) or "") for idx, r in rooms_df.iterrows()}

    room_free = {(day, slot): set(room_ids) for day in days for slot in range(1, periods_per_day + 1)}
    grids = {b: pd.DataFrame("Free", index=days, columns=periods) for b in batches}
    free_slots = {b: [(d, s) for d in days for s in range(1, periods_per_day + 1)] for b in batches}
    assignments = []

    def candidates(subject_code):
        return sub_teacher_map.get(subject_code.lower(), teacher_list)

    def find_room(pref, day, slot):
        avail = room_free.get((day, slot), set())
        if pref:
            for rid in list(avail):
                if pref.lower() in room_types.get(rid, "").lower():
                    return rid
        if avail:
            return next(iter(avail))
        return None

    for b in batches:
        sessions = batch_sessions[b][:]
        random.shuffle(sessions)
        random.shuffle(free_slots[b])
        for s in sessions:
            placed = False
            cand_teachers = list(candidates(s["subject_code"]))
            random.shuffle(cand_teachers)
            for day, slot in list(free_slots[b]):
                room = find_room(s.get("preferred_room", ""), day, slot)
                if not room:
                    continue
                for t in cand_teachers:
                    if teacher_load[t] >= per_teacher_max or (day, slot, t.lower()) in mem_teacher_busy:
                        continue
                    entry = f"{s['subject_name']} ({t}, {room})"
                    grids[b].at[day, f"P{slot}"] = entry
                    mem_teacher_busy.add((day, slot, t.lower()))
                    mem_room_busy.add((day, slot, room.lower()))
                    room_free.get((day, slot), set()).discard(room)
                    teacher_load[t] += 1
                    assignments.append({
                        "department": dept, "class_name": b, "day": day, "slot": slot,
                        "subject": s["subject_name"], "subject_type": s["type"],
                        "teacher": t, "room": room
                    })
                    free_slots[b].remove((day, slot))
                    placed = True
                    break
                if placed:
                    break
            if not placed and free_slots[b]:
                day, slot = free_slots[b][0]
                available_rooms = list(room_free.get((day, slot), []))
                if not available_rooms:
                    continue
                room = random.choice(available_rooms)
                available_teachers = [t for t in teacher_list if teacher_load[t] < per_teacher_max] or teacher_list or []
                if not available_teachers:
                    continue
                t = random.choice(available_teachers)
                entry = f"{s['subject_name']} ({t}, {room})"
                grids[b].at[day, f"P{slot}"] = entry
                mem_teacher_busy.add((day, slot, t.lower()))
                mem_room_busy.add((day, slot, room.lower()))
                room_free.get((day, slot), set()).discard(room)
                teacher_load[t] += 1
                assignments.append({
                    "department": dept, "class_name": b, "day": day, "slot": slot,
                    "subject": s["subject_name"], "subject_type": s["type"],
                    "teacher": t, "room": room
                })
                free_slots[b].remove((day, slot))
            if time.time() - start > timeout_seconds:
                return {"status": "fail", "message": "Timeout reached during scheduling."}

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        for a in assignments:
            cur.execute("""INSERT INTO timetable_assignments
                           (department,class_name,day,slot,subject,subject_type,teacher,room)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (a["department"], a["class_name"], a["day"], a["slot"], a["subject"],
                         a["subject_type"], a["teacher"], a["room"]))
        conn.commit()
    except Exception as e:
        conn.rollback()
        cur.close()
        conn.close()
        return {"status": "error", "message": f"DB save error: {e}"}
    cur.close()
    conn.close()

    out = f"{OUT_DIR}/timetable_{dept}.xlsx"
    with pd.ExcelWriter(out, engine="openpyxl") as writer:
        for b, grid in grids.items():
            grid.to_excel(writer, sheet_name=b[:31])

    grids_dict = {}
    for b, grid in grids.items():
        grids_dict[b] = grid.fillna("Free").to_dict(orient="records")
        grids_dict[b + "_columns"] = grid.columns.tolist()

    return {
        "status": "ok",
        "message": f"Timetable generated for {dept}. Excel: {out}",
        "num_assignments": len(assignments),
        "excel": out,
        "grids": grids_dict
    }
