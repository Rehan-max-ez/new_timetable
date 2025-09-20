import pandas as pd
from app.database import get_db_connection

def save_excel_to_mysql(file_path, category, department):
    # Map category → base table name
    table_map = {
    "teachers": "teachers_raw",
    "subjects": "subjects_raw",
    "rooms": "rooms_raw",
    "teacher_subject_map": "teacher_subject_map"
    }


    if category not in table_map:
        return f"Invalid category: {category}"

    # Final table name includes department
    table_name = f"{table_map[category]}_{department.lower()}"

    # Read Excel into Pandas
    df = pd.read_excel(file_path)
    df.columns = [c.strip().replace(" ", "_") for c in df.columns]

    conn = get_db_connection()
    cursor = conn.cursor()

    # Create table dynamically
    create_query = f"CREATE TABLE IF NOT EXISTS {table_name} (id INT AUTO_INCREMENT PRIMARY KEY, "
    for col in df.columns:
        create_query += f"{col} VARCHAR(255), "
    create_query = create_query.rstrip(", ") + ")"
    cursor.execute(create_query)

    # Clear old data on re-upload
    cursor.execute(f"TRUNCATE TABLE {table_name}")

    # Insert rows
    for _, row in df.iterrows():
        placeholders = ", ".join(["%s"] * len(df.columns))
        insert_query = f"INSERT INTO {table_name} ({', '.join(df.columns)}) VALUES ({placeholders})"
        cursor.execute(insert_query, tuple(str(x) for x in row.values))

    conn.commit()
    cursor.close()
    conn.close()

    return f"{category.capitalize()} data uploaded successfully → {table_name}"
