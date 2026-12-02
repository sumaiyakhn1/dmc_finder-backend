import pandas as pd
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
import json
import os
import requests

# =============================
# FASTAPI APP
# =============================
app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# =============================
# GLOBAL STORAGE
# =============================
college_to_exam = {}
exam_to_file = {}

# =============================
# VISITOR COUNTER
# =============================
VISIT_FILE = "visit_count.json"
STARTING_COUNT = 4246

def load_visit_count():
    if not os.path.exists(VISIT_FILE):
        return STARTING_COUNT
    try:
        with open(VISIT_FILE, "r") as f:
            data = json.load(f)
            return data.get("count", STARTING_COUNT)
    except:
        return STARTING_COUNT

def save_visit_count(count):
    with open(VISIT_FILE, "w") as f:
        json.dump({"count": count}, f)

visit_count = load_visit_count()

def increment_visit():
    global visit_count
    visit_count += 1
    save_visit_count(visit_count)

@app.get("/visits")
def get_visits():
    return {"visits": visit_count}


# =============================
# SEARCH QUERY MODEL
# =============================
class SearchQuery(BaseModel):
    roll_no: str


# =============================
# LOAD EXCEL MAPPINGS
# =============================
def load_excel_mappings():
    global college_to_exam

    import glob
    files = glob.glob("data/mapping_*.xlsx")

    for file in files:
        print(f"[INIT] Loading mapping file: {file}")

        df = pd.read_excel(file, dtype=str)
        df = df.map(lambda x: x.strip() if isinstance(x, str) else x)
        df = df.fillna("")

        def clean_num(val):
            if not isinstance(val, str):
                return ""
            val = val.replace(".0", "")
            if "e+" in val.lower():
                try:
                    return str(int(float(val)))
                except:
                    return val
            return val

        for col in df.columns:
            df[col] = df[col].apply(clean_num)

        df.columns = [c.strip() for c in df.columns]

        col_college = None
        col_exam = None

        for col in df.columns:
            name = col.lower()
            if "roll" in name and "exam" not in name:
                col_college = col
            if "exam" in name:
                col_exam = col

        if not col_college or not col_exam:
            raise RuntimeError(f"Invalid mapping file: {file}")

        print(f"[INIT] {file} -> College='{col_college}', Exam='{col_exam}'")

        for _, row in df.iterrows():
            college = row[col_college]
            exam = row[col_exam]
            if college.isdigit() and exam.isdigit():
                college_to_exam[college] = exam

    print(f"[DONE] Loaded {len(college_to_exam)} college->exam mappings")


# =============================
# EXTRACT ROLL FROM FILENAME
# =============================
def extract_roll(file_name: str) -> str:
    """Extract roll number from filename.
    Handles:
      1260100022: 12th DMC.pdf  -> 1260100022
      1234567890_something.pdf  -> 1234567890
      1234567890.pdf            -> 1234567890
    """
    if ":" in file_name:
        return file_name.split(":")[0].strip()
    if "_" in file_name:
        return file_name.split("_")[0]
    return file_name.split(".")[0]


# =============================
# LOAD FROM DRIVE API (LIVE)
# =============================
DRIVE_FOLDER_ID = os.environ.get("DRIVE_FOLDER_ID", "17XwP50RULOJ6L7S7XKj8Xb-HA9mUy4pq")
GOOGLE_API_KEY  = os.environ.get("GOOGLE_API_KEY", "")

def load_drive_from_api():
    """Fetch all PDFs from the configured Drive folder using Google API key.
    The folder must be shared as 'Anyone with the link can view'.
    Set GOOGLE_API_KEY and DRIVE_FOLDER_ID in environment variables.
    """
    if not GOOGLE_API_KEY:
        print("[DRIVE] No GOOGLE_API_KEY set — skipping live Drive sync")
        return 0

    base_url = "https://www.googleapis.com/drive/v3/files"
    params = {
        "q": f"'{DRIVE_FOLDER_ID}' in parents and mimeType='application/pdf' and trashed=false",
        "fields": "nextPageToken,files(id,name)",
        "pageSize": 1000,
        "key": GOOGLE_API_KEY,
    }

    loaded = 0
    page = 0

    while True:
        resp = requests.get(base_url, params=params, timeout=30)
        if not resp.ok:
            print(f"[DRIVE] API error {resp.status_code}: {resp.text[:200]}")
            break

        data = resp.json()
        files = data.get("files", [])
        page += 1
        print(f"[DRIVE] Page {page}: {len(files)} files")

        for f in files:
            file_name = f.get("name", "").strip()
            file_id = f.get("id", "").strip()
            roll = extract_roll(file_name)
            if roll.isdigit():
                exam_to_file[roll] = {
                    "File Name": file_name,
                    "File ID": file_id,
                    "Path": f"/{DRIVE_FOLDER_ID}",
                }
                loaded += 1

        next_token = data.get("nextPageToken")
        if not next_token:
            break
        params["pageToken"] = next_token

    print(f"[DRIVE] Loaded {loaded} files from Drive API")
    return loaded


# =============================
# LOAD DRIVE INDEX CSV (FALLBACK)
# =============================
def load_drive_index():
    """Load from local CSV files. Used as fallback when no API key is set."""
    import glob
    files = glob.glob("data/drive_index*.csv")

    for file in files:
        print(f"[INIT] Loading drive index: {file}")
        try:
            df = pd.read_csv(file)
        except Exception as e:
            print(f"[ERROR] Failed to load {file}: {e}")
            continue

        df.columns = [c.strip().strip('"').strip("'") for c in df.columns]

        required = ["File Name", "File ID", "Path"]
        for c in required:
            if c not in df.columns:
                raise RuntimeError(f"Drive index missing required columns in {file}")

        for _, row in df.iterrows():
            file_name = str(row["File Name"]).strip()
            file_id = str(row["File ID"]).strip()
            path = str(row["Path"]).strip()
            roll = extract_roll(file_name)
            if roll.isdigit():
                exam_to_file[roll] = {
                    "File Name": file_name,
                    "File ID": file_id,
                    "Path": path,
                }

    print(f"[DONE] Loaded {len(exam_to_file)} exam->file mappings from {len(files)} CSV files")


# =============================
# STARTUP
# =============================
@app.on_event("startup")
def on_startup():
    print("==== BUILDING INDEXES ====")
    load_excel_mappings()
    # Try live Drive sync first; fall back to CSV if no API key
    fetched = load_drive_from_api()
    if fetched == 0:
        load_drive_index()
    print("==== INDEX BUILD COMPLETE ====")


# =============================
# HELPER FUNCTION
# =============================
def build_result(exam_roll, college_roll=None):
    file = exam_to_file.get(exam_roll)
    if not file:
        return None

    return {
        "college_roll": college_roll,
        "exam_roll": exam_roll,
        "file_name": file["File Name"],
        "path": file["Path"],
        "drive_view_url": f"https://drive.google.com/file/d/{file['File ID']}/view",
        "drive_download_url": f"https://drive.google.com/uc?export=download&id={file['File ID']}",
    }


# =============================
# MAIN SEARCH ENDPOINT
# =============================
@app.post("/search")
def search(query: SearchQuery):
    increment_visit()

    roll = query.roll_no.strip()

    # 1. Try via College -> Exam mapping
    if roll in college_to_exam:
        exam_roll = college_to_exam[roll]
        result = build_result(exam_roll, roll)
        if result:
            return result

    # 2. Try direct (roll number matches filename directly)
    result = build_result(roll)
    if result:
        return result

    raise HTTPException(status_code=404, detail="Roll Number not found")


# =============================
# RELOAD ENDPOINT
# =============================
@app.get("/reload")
def reload_data():
    """Re-fetch everything from scratch. Call this after uploading new PDFs to Drive."""
    global college_to_exam, exam_to_file
    college_to_exam = {}
    exam_to_file = {}
    load_excel_mappings()
    fetched = load_drive_from_api()
    if fetched == 0:
        load_drive_index()
    return {
        "status": "reloaded",
        "mapping_count": len(college_to_exam),
        "file_count": len(exam_to_file),
        "source": "drive_api" if fetched > 0 else "csv",
    }


# =============================
# HEALTH CHECK
# =============================
@app.get("/health")
def health():
    return {
        "status": "ok",
        "mapping_count": len(college_to_exam),
        "file_count": len(exam_to_file),
        "visits": visit_count,
        "drive_api_enabled": bool(GOOGLE_API_KEY),
    }
