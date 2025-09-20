import os
from flask import Blueprint, request, render_template, redirect, url_for, flash, jsonify, send_file
from werkzeug.utils import secure_filename
import pandas as pd

from app.excel_import import save_excel_to_mysql
from app.database import save_config, build_teacher_subject_map, get_db_connection, fetch_all_data
from app.scheduler import generate_timetable

routes = Blueprint("routes", __name__)

UPLOAD_FOLDER = "data"
ALLOWED_EXTENSIONS = {"xlsx"}

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

# ------------------ Upload Page ------------------
@routes.route("/", methods=["GET", "POST"])
def upload_file():
    messages = []

    if request.method == "POST":
        department = request.form.get("department")
        if not department:
            return "⚠️ Please select a department."

        # ---- Config values ----
        days_per_week = request.form.get("days_per_week")
        periods_per_day = request.form.get("periods_per_day")
        num_batches = request.form.get("num_batches")

        if days_per_week:
            save_config("days_per_week", days_per_week, department)
        if periods_per_day:
            save_config("periods_per_day", periods_per_day, department)
        if num_batches:
            save_config("num_batches", num_batches, department)

        # ---- Teachers file ----
        teacher_file = request.files.get("teachers_file")
        if teacher_file and allowed_file(teacher_file.filename):
            filename = secure_filename(teacher_file.filename)
            path = os.path.join(UPLOAD_FOLDER, filename)
            teacher_file.save(path)
            messages.append(save_excel_to_mysql(path, "teachers", department))
            build_teacher_subject_map(department)

        # ---- Subjects file ----
        subject_file = request.files.get("subjects_file")
        if subject_file and allowed_file(subject_file.filename):
            filename = secure_filename(subject_file.filename)
            path = os.path.join(UPLOAD_FOLDER, filename)
            subject_file.save(path)
            messages.append(save_excel_to_mysql(path, "subjects", department))

        # ---- Classrooms file ----
        rooms_file = request.files.get("rooms_file")
        if rooms_file and allowed_file(rooms_file.filename):
            filename = secure_filename(rooms_file.filename)
            path = os.path.join(UPLOAD_FOLDER, filename)
            rooms_file.save(path)
            messages.append(save_excel_to_mysql(path, "rooms", department))

        messages.append(f"✅ Files and configuration saved for {department} department.")
        # Redirect to subject selection after upload
        return redirect(url_for("routes.select_subjects", department=department))

    return render_template("upload.html")

# ------------------ Subject Selection Page ------------------
#@routes.route("/select_subjects/<department>", methods=["GET", "POST"])
#def select_subjects(department):
    dept = department.lower()
    data = fetch_all_data(dept)
    subjects_df = data["subjects"]
    num_batches = int(data["config"].get("num_batches", 1))

    if request.method == "POST":
        # collect selected subjects, types, weekly count
        selections = {}
        for key, value in request.form.items():
            # key format: subjectcode_type_batch
            if key.startswith("weekly_"):
                parts = key.split("_")
                subj, stype, batch = parts[1], parts[2], parts[3]
                selections.setdefault(subj, {})[stype] = int(value)

        # store selections in config table for this dept
        save_config("selected_subjects", selections, department)
        return redirect(url_for("routes.generate_timetable_route", department=department))

    # Prepare subjects with available types
    subjects_list = []
    for _, row in subjects_df.iterrows():
        subj_code = str(row.get("SubjectCode") or row.get("subjectcode") or "").strip()
        subj_name = str(row.get("SubjectName") or row.get("subjectname") or subj_code)
        subjects_list.append({"code": subj_code, "name": subj_name})

    return render_template("select_subjects.html",
                           department=department,
                           subjects=subjects_list,
                           num_batches=num_batches)
@routes.route("/select_subjects/<department>", methods=["GET", "POST"])
def select_subjects(department):
    dept = department.lower()
    data = fetch_all_data(dept)
    subjects_df = data["subjects"]
    num_batches = int(data["config"].get("num_batches", 1))

    if request.method == "POST":
        selections = {}
        for subj in subjects_df.to_dict(orient="records"):
            code = subj.get("SubjectCode") or subj.get("subjectcode") or ""
            code = str(code).strip()
            selections[code] = {}

            for stype in ["Lecture", "Lab", "Tutorial"]:
                check_key = f"{code}_{stype}_check"
                hours_key = f"{code}_{stype}_hours"
                if check_key in request.form and request.form.get(hours_key):
                    try:
                        hours = int(request.form.get(hours_key, 0))
                        if hours > 0:
                            selections[code][stype] = hours
                    except ValueError:
                        continue

        # save JSON for scheduler
        sel_path = os.path.join("configs", f"subject_selection_{dept}.json")
        os.makedirs("configs", exist_ok=True)
        import json
        with open(sel_path, "w", encoding="utf-8") as f:
            json.dump(selections, f, indent=2)

        flash("✅ Subject selection saved successfully!", "success")
        return redirect(url_for("routes.generate_timetable_route", department=department))

    # Prepare subjects list for template
    subjects_list = []
    for _, row in subjects_df.iterrows():
        subj_code = str(row.get("SubjectCode") or row.get("subjectcode") or "").strip()
        subj_name = str(row.get("SubjectName") or row.get("subjectname") or subj_code)
        subjects_list.append({"code": subj_code, "name": subj_name})

    return render_template("select_subjects.html",
                           department=department,
                           subjects=subjects_list,
                           num_batches=num_batches)

# ------------------ Generate Timetable ------------------
@routes.route("/generate/<department>", methods=["GET", "POST"])
def generate_timetable_route(department):
    dept = department.lower()
    result = generate_timetable(dept, timeout_seconds=120)
    if result.get("status") == "ok":
        return redirect(url_for("routes.view_timetable", department=department))
    else:
        return jsonify(result), 400

# ------------------ Download ------------------
# ------------------ Download ------------------
@routes.route("/download/<department>")
def download_timetable(department):
    # Always resolve to project root /data/ folder
    base_dir = os.path.abspath(os.path.dirname(__file__))  # this is /app
    project_root = os.path.dirname(base_dir)              # go up one -> project root
    file_path = os.path.join(project_root, "data", f"timetable_{department.lower()}.xlsx")

    if not os.path.exists(file_path):
        return f"No timetable file found for {department}. Please generate it first.", 404

    return send_file(
        file_path,
        as_attachment=True,
        download_name=f"{department.upper()}_Timetable.xlsx"
    )

# ------------------ View Timetable ------------------
@routes.route("/view/<department>")
def view_timetable(department):
    file_path = f"data/timetable_{department.lower()}.xlsx"
    if not os.path.exists(file_path):
        return f"Timetable not generated yet for {department}.", 404

    df_dict = pd.read_excel(file_path, sheet_name=None)
    timetables = {}
    for sheet, df in df_dict.items():
        timetables[sheet] = df.fillna("Free").to_dict(orient="records")
        timetables[sheet + "_columns"] = df.columns.tolist()
    return render_template("view_timetable.html", timetables=timetables, department=department)
