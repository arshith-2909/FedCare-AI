"""Dataset endpoints"""
import json
import os
import shutil
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Header
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from typing import List, Optional
from app.db import get_db
from app.models import Dataset, Hospital, DiseaseServer, ServerMember, MemberStatus
from app.schemas.dataset import DatasetResponse, DatasetStats
from app.core import settings

router = APIRouter(prefix="/datasets", tags=["Datasets"])


@router.get("/", response_model=List[DatasetResponse])
async def list_datasets(
    server_id: int = None,
    x_user_role: Optional[str] = Header(None),
    x_hospital_id: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """Get all datasets, optionally filtered by server_id."""
    is_admin = bool(x_user_role and x_user_role.upper() == "ADMIN")
    query = select(Dataset).order_by(Dataset.created_at.desc())
    if server_id:
        query = query.where(Dataset.server_id == server_id)
    if not is_admin:
        if not x_hospital_id:
            raise HTTPException(status_code=403, detail="Hospital ID header required")
        query = query.where(Dataset.hospital_id == int(x_hospital_id))

    result = await db.execute(query)
    datasets = result.scalars().all()

    response = []
    for ds in datasets:
        hosp_result = await db.execute(select(Hospital).where(Hospital.id == ds.hospital_id))
        hospital = hosp_result.scalar_one_or_none()

        response.append(DatasetResponse(
            id=ds.id,
            hospital_id=ds.hospital_id,
            server_id=ds.server_id,
            filename=ds.filename,
            file_path=ds.file_path,
            row_count=ds.row_count,
            feature_count=ds.feature_count,
            columns=ds.columns,
            target_column=ds.target_column,
            file_size_kb=ds.file_size_kb,
            created_at=ds.created_at,
            hospital_name=hospital.name if hospital else None,
        ))

    return response


@router.post("/upload", response_model=DatasetResponse)
async def upload_dataset(
    server_id: int = Form(...),
    hospital_id: Optional[int] = Form(None),
    target_column: Optional[str] = Form(None),
    file: UploadFile = File(...),
    x_hospital_id: Optional[str] = Header(None),
    x_user_role: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db)
):
    """Upload a new dataset for a hospital and server."""
    is_admin = bool(x_user_role and x_user_role.upper() == "ADMIN")

    if hospital_id is None:
        if x_hospital_id:
            hospital_id = int(x_hospital_id)
        else:
            raise HTTPException(status_code=400, detail="hospital_id is required")

    if not is_admin and x_hospital_id and int(x_hospital_id) != int(hospital_id):
        raise HTTPException(status_code=403, detail="Hospitals can upload only their own dataset")

    # Ensure server exists
    server_result = await db.execute(select(DiseaseServer).where(DiseaseServer.id == server_id))
    server = server_result.scalar_one_or_none()
    if not server:
        raise HTTPException(status_code=404, detail="Server not found")

    # Ensure hospital exists
    hosp_result = await db.execute(select(Hospital).where(Hospital.id == hospital_id))
    hospital = hosp_result.scalar_one_or_none()
    if not hospital:
        raise HTTPException(status_code=404, detail="Hospital not found")

    # Ensure membership for non-admin uploads
    if not is_admin:
        member_result = await db.execute(
            select(ServerMember).where(
                ServerMember.server_id == server_id,
                ServerMember.hospital_id == hospital_id,
            )
        )
        member = member_result.scalar_one_or_none()
        if not member or member.status != MemberStatus.APPROVED:
            raise HTTPException(status_code=403, detail="Hospital must join server before uploading dataset")

    # Validate file extension
    filename_lower = (file.filename or '').lower()
    if not (filename_lower.endswith('.csv') or filename_lower.endswith('.txt')):
        raise HTTPException(status_code=400, detail="Only .csv and .txt files are supported")

    # Create directories
    upload_dir = os.path.join(settings.DATA_DIR, "uploads", f"hospital_{hospital_id}")
    os.makedirs(upload_dir, exist_ok=True)
    ext = ".csv" if filename_lower.endswith(".csv") else ".txt"
    file_path = os.path.join(upload_dir, f"server_{server_id}{ext}")
    
    # Save file
    try:
        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not save file: {str(e)}")

    # Parse file for metadata (supports .csv and .txt with various delimiters)
    import asyncio
    from functools import partial
    loop = asyncio.get_event_loop()
    
    try:
        # Enhanced robust delimiter detection - Run in executor to avoid blocking loop
        def parse_data():
            try:
                df = pd.read_csv(file_path, sep=None, engine='python')
                if df.shape[1] <= 1:
                    for s in [',', '\t', ';', r'\s+']:
                        df = pd.read_csv(file_path, sep=s, engine='python')
                        if df.shape[1] > 1:
                            break
            except Exception:
                df = pd.read_csv(file_path)
            return df

        df = await loop.run_in_executor(None, parse_data)


        if df.shape[1] <= 1:
            raise ValueError("CSV/TXT parsing failed: Only one column detected. Please check delimiters (comma, tab, or space).")

        row_count = len(df)
        columns = list(df.columns)

        # Determine target column — prefer explicit form input, else server config, else auto-detect
        configured_target = (target_column or server.target_column or "").strip()
        common_targets = [
            configured_target, 'target', 'outcome', 'Outcome', 'label', 'Label',
            'class', 'Class', 'diagnosis', 'Diagnosis', 'result', 'Result', 'y'
        ]

        detected_target_column = None
        for candidate in common_targets:
            if candidate and candidate in columns:
                detected_target_column = candidate
                break

        # If configured target isn't found, don't fail hard.
        # Fallback to standard detection / last-column heuristic for real-world CSV variations.
        if configured_target and configured_target not in columns:
            print(
                f"[datasets] Target column '{configured_target}' not present in uploaded file. "
                f"Falling back to auto-detection from columns: {columns}"
            )

        if detected_target_column is None:
            detected_target_column = columns[-1]

        server.target_column = detected_target_column
        feature_columns = [col for col in columns if col != detected_target_column]
        feature_count = len(feature_columns)
        file_size_kb = round(os.path.getsize(file_path) / 1024, 2)
        server.feature_columns = json.dumps(feature_columns)
            
    except Exception as e:
        if os.path.exists(file_path):
            os.remove(file_path)
        raise HTTPException(status_code=400, detail=f"Invalid CSV file: {str(e)}")


    # Create database record
    dataset = Dataset(
        hospital_id=hospital_id,
        server_id=server_id,
        filename=file.filename,
        file_path=file_path,
        row_count=row_count,
        feature_count=feature_count,
        columns=json.dumps(columns),
        target_column=detected_target_column,
        file_size_kb=file_size_kb
    )
    
    db.add(dataset)
    await db.commit()
    await db.refresh(dataset)

    return DatasetResponse(
        id=dataset.id,
        hospital_id=dataset.hospital_id,
        server_id=dataset.server_id,
        filename=dataset.filename,
        file_path=dataset.file_path,
        row_count=dataset.row_count,
        feature_count=dataset.feature_count,
        columns=dataset.columns,
        target_column=dataset.target_column,
        file_size_kb=dataset.file_size_kb,
        created_at=dataset.created_at,
        hospital_name=hospital.name if hospital else None,
    )


@router.get("/stats", response_model=DatasetStats)
async def get_dataset_stats(server_id: int = 1, db: AsyncSession = Depends(get_db)):
    """Get aggregate statistics for datasets."""
    result = await db.execute(
        select(Dataset).where(Dataset.server_id == server_id)
    )
    datasets = result.scalars().all()

    if not datasets:
        return DatasetStats(
            total_datasets=0, total_rows=0, total_hospitals=0,
            columns=[], per_hospital=[]
        )

    total_rows = sum(ds.row_count for ds in datasets)
    hospital_ids = set(ds.hospital_id for ds in datasets)
    
    try:
        columns = json.loads(datasets[0].columns) if datasets[0].columns else []
    except:
        columns = []

    per_hospital = []
    # Deduplicate by hospital and sum rows
    hosp_summary = {}
    for ds in datasets:
        if ds.hospital_id not in hosp_summary:
            hosp_result = await db.execute(select(Hospital).where(Hospital.id == ds.hospital_id))
            hospital = hosp_result.scalar_one_or_none()
            hosp_summary[ds.hospital_id] = {
                "hospital_id": ds.hospital_id,
                "hospital_name": hospital.name if hospital else f"Hospital {ds.hospital_id}",
                "rows": 0,
                "filename": ds.filename,
                "size_kb": 0
            }
        hosp_summary[ds.hospital_id]["rows"] += ds.row_count
        hosp_summary[ds.hospital_id]["size_kb"] += ds.file_size_kb

    per_hospital = list(hosp_summary.values())

    return DatasetStats(
        total_datasets=len(datasets),
        total_rows=total_rows,
        total_hospitals=len(hospital_ids),
        columns=columns,
        per_hospital=per_hospital,
    )


@router.get("/{dataset_id}", response_model=DatasetResponse)
async def get_dataset(
    dataset_id: int,
    x_user_role: Optional[str] = Header(None),
    x_hospital_id: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """Get a specific dataset."""
    result = await db.execute(select(Dataset).where(Dataset.id == dataset_id))
    ds = result.scalar_one_or_none()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found")

    is_admin = bool(x_user_role and x_user_role.upper() == "ADMIN")
    if not is_admin:
        if not x_hospital_id or int(x_hospital_id) != int(ds.hospital_id):
            raise HTTPException(status_code=403, detail="Access denied")

    hosp_result = await db.execute(select(Hospital).where(Hospital.id == ds.hospital_id))
    hospital = hosp_result.scalar_one_or_none()

    return DatasetResponse(
        id=ds.id,
        hospital_id=ds.hospital_id,
        server_id=ds.server_id,
        filename=ds.filename,
        file_path=ds.file_path,
        row_count=ds.row_count,
        feature_count=ds.feature_count,
        columns=ds.columns,
        target_column=ds.target_column,
        file_size_kb=ds.file_size_kb,
        created_at=ds.created_at,
        hospital_name=hospital.name if hospital else None,
    )


@router.get("/{dataset_id}/preview")
async def preview_dataset(
    dataset_id: int,
    rows: int = 10,
    x_user_role: Optional[str] = Header(None),
    x_hospital_id: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """Preview first N rows of a dataset."""
    result = await db.execute(select(Dataset).where(Dataset.id == dataset_id))
    ds = result.scalar_one_or_none()
    if not ds:
        raise HTTPException(status_code=404, detail="Dataset not found")

    is_admin = bool(x_user_role and x_user_role.upper() == "ADMIN")
    if not is_admin:
        if not x_hospital_id or int(x_hospital_id) != int(ds.hospital_id):
            raise HTTPException(status_code=403, detail="Access denied")

    try:
        df = pd.read_csv(ds.file_path, nrows=rows)
        return {
            "columns": list(df.columns),
            "rows": df.to_dict(orient="records"),
            "total_rows": ds.row_count,
            "shape": [ds.row_count, ds.feature_count + 1],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error reading dataset: {str(e)}")

@router.delete("/clear/{server_id}")
async def clear_datasets(
    server_id: int,
    x_user_role: Optional[str] = Header(None),
    db: AsyncSession = Depends(get_db),
):
    """Delete all datasets for a server to permit a fresh start with real data."""
    if not x_user_role or x_user_role.upper() != "ADMIN":
        raise HTTPException(status_code=403, detail="Only admins can clear datasets")
    # Delete database records
    from sqlalchemy import delete
    await db.execute(delete(Dataset).where(Dataset.server_id == server_id))
    
    # Delete physical files
    uploads_root = os.path.join(settings.DATA_DIR, "uploads")
    for hid in range(1, 100):
        target_file_csv = os.path.join(uploads_root, f"hospital_{hid}", f"server_{server_id}.csv")
        target_file_txt = os.path.join(uploads_root, f"hospital_{hid}", f"server_{server_id}.txt")
        for target_path in [target_file_csv, target_file_txt]:
            if not os.path.exists(target_path):
                continue
            try:
                os.remove(target_path)
            except Exception as e:
                print(f"Error deleting file {target_path}: {e}")
    
    await db.commit()
    return {"message": "All datasets and files cleared for this server."}
