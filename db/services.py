from sqlalchemy import JSON
import sys
from pathlib import Path
# Add project root to sys.path to resolve 'db' imports when running the script directly
sys.path.append(str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI,UploadFile,HTTPException,File, Request
from pydantic import UUID4
from db import database as _database
from typing import TYPE_CHECKING,Annotated
from db import models as _models

from db import schemas as _schemas

import uuid


if TYPE_CHECKING:
    from sqlalchemy.orm import Session

UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok = True)   #creates directory if true




def get_db():
    db = _database.SessionLocal()
    try:
        yield db
    finally:
        db.close()


async def get_redis(request: Request):
    return request.app.state.redis


async def create_file(files: Annotated[ list[UploadFile],File(...)], db:"Session", parent_folder_id: str | None = None) -> list[_models.File]:
    created_files = []
    for file in files:
        file_id = str(uuid.uuid4())
        original_name = Path(file.filename).name  # to avoid path injection
        save_path = UPLOAD_DIR / f"{file_id}_{original_name}"

        with open(save_path,"wb") as f:
            while chunk := await file.read(12500 * 12500):  # 100 mb reads (can be increased for faster)
                f.write(chunk)

        file_size_bytes = 0
        try:
            # Fetch the file size in bytes
            file_size_bytes = save_path.stat().st_size
            print(f"File size: {file_size_bytes} bytes")
        except FileNotFoundError:
            print("The specified file does not exist.")

        parent_uuid = uuid.UUID(parent_folder_id) if parent_folder_id else None

        dbfile = _models.File(
            id=file_id,
            filename=original_name,
            filepath=str(save_path),
            size_bytes=file_size_bytes,
            file_metadata={},
            parent_folder_id=parent_uuid
        )

        db.add(dbfile)
        db.commit()
        db.refresh(dbfile)
        created_files.append(dbfile)

    return created_files

def get_file_path(file_id:str,db:"Session")->str:

    retpath = db.query(_models.File.filepath).filter(_models.File.id==file_id).scalar()

    return retpath




def get_files(db: "Session") :
    
       
    rows = db.query(_models.File.id,_models.File.filename).all()    


    return [(row[0],row[1]) for row in rows]

    # rows = db.query(
    #     _models.File.id,
    #     _models.File.filename
    # ).all()

    # return [
    #     _schemas.FileSummary(
    #         id=row[0],
    #         filename=row[1]
    #     )
    #     for row in rows
    # ]    


def download_file(file_id : str,db:"Session"):
    dbfile = db.query(_models.File).filter(_models.File.id==file_id).first()
    if dbfile is None:
        raise HTTPException(status_code=404, detail="File not found in database")
    return (dbfile.filepath,dbfile.filename)

def delete_file(file_id :str,db:"Session") -> str:
    dbfile = db.query(_models.File).filter(_models.File.id==file_id).first()
    if dbfile is None:
        raise HTTPException(status_code=404, detail="File not found in database")

    file_path = Path(dbfile.filepath)
    file_path.unlink(missing_ok=True)

    db.delete(dbfile)
    db.commit()

    return "deleted:   "+dbfile.filename


#filesystem services ----------------------------------------------------------------

def resolve_path_to_folder(path_str: str | None, db: "Session") -> _models.Folder | None:
    if not path_str:
        return None
    
    parts = [p for p in path_str.split("/") if p]
    current_parent_id = None
    current_folder = None
    
    for part in parts:
        current_folder = db.query(_models.Folder).filter(
            _models.Folder.parent_folder_id == current_parent_id,
            _models.Folder.name == part
        ).first()
        if current_folder is None:
            raise HTTPException(status_code=404, detail=f"Folder '{part}' not found")
        current_parent_id = current_folder.id
        
    return current_folder


def create_folder(name: str, parent_folder_id: str | None, db: "Session") -> _schemas.Folder:
    if not name or "/" in name:
        raise HTTPException(status_code=400, detail="Invalid folder name")
    
    parent_uuid = uuid.UUID(parent_folder_id) if parent_folder_id else None

    # Check uniqueness
    existing = db.query(_models.Folder).filter(
        _models.Folder.parent_folder_id == parent_uuid,
        _models.Folder.name == name
    ).first()
    
    if existing:
        raise HTTPException(status_code=400, detail="Folder already exists")
        
    folder_id = str(uuid.uuid4())
    db_folder = _models.Folder(
        id=folder_id,
        name=name,
        parent_folder_id=parent_uuid
    )
    db.add(db_folder)
    db.commit()
    db.refresh(db_folder)
    return _schemas.Folder.model_validate(db_folder)


def get_folder_contents(folder_id: str | None, db: "Session"):
    folder_uuid = uuid.UUID(folder_id) if folder_id else None
    
    folders = db.query(_models.Folder).filter(
        _models.Folder.parent_folder_id == folder_uuid
    ).order_by(_models.Folder.name).all()
    
    files = db.query(_models.File).filter(
        _models.File.parent_folder_id == folder_uuid
    ).order_by(_models.File.filename).all()
    
    return folders, files


def delete_folder_recursive(folder_id: str, db: "Session"):
    folder_uuid = uuid.UUID(folder_id) if isinstance(folder_id, str) else folder_id
    
    # Find this folder
    folder = db.query(_models.Folder).filter(_models.Folder.id == folder_uuid).first()
    if folder is None:
        raise HTTPException(status_code=404, detail="Folder not found")
        
    # Find all child subfolders
    child_folders = db.query(_models.Folder).filter(_models.Folder.parent_folder_id == folder_uuid).all()
    for child in child_folders:
        delete_folder_recursive(child.id, db)
        
    # Find all files directly in this folder
    files = db.query(_models.File).filter(_models.File.parent_folder_id == folder_uuid).all()
    for file in files:
        # delete physical file
        file_path = Path(file.filepath)
        file_path.unlink(missing_ok=True)
        # delete DB record
        db.delete(file)
        
    # Finally delete the folder itself
    db.delete(folder)
    db.commit()


def updateMetadata(file_id:str,updated_metadata:JSON,db:"Session"):
    dbfile = db.query(_models.File).filter(_models.File.id==file_id).first()
    if dbfile is None:
        raise HTTPException(status_code=404, detail="File not found in database")

    current_metadata = dbfile.file_metadata or {}
    
    dbfile.file_metadata = {
        **current_metadata,  #previous metadata
        **updated_metadata  #new metadata (will overwrite if key already exists)
    }

    db.commit()
    db.refresh(dbfile)

    return _schemas.File.model_validate(dbfile)


def get_folder_by_id(folder_id: str | uuid.UUID | None, db: "Session") -> _models.Folder | None:
    if not folder_id:
        return None
    try:
        folder_uuid = uuid.UUID(str(folder_id)) if isinstance(folder_id, str) else folder_id
    except (ValueError, AttributeError):
        return None
    return db.query(_models.Folder).filter(_models.Folder.id == folder_uuid).first()


def get_breadcrumbs(folder_id: str | uuid.UUID | None, db: "Session") -> list[dict]:
    breadcrumbs = [{"name": "Root", "id": None}]
    if not folder_id:
        return breadcrumbs

    folder = get_folder_by_id(folder_id, db)
    if not folder:
        return breadcrumbs

    trail = []
    current = folder
    while current is not None:
        trail.append({"name": current.name, "id": str(current.id)})
        if current.parent_folder_id:
            current = get_folder_by_id(current.parent_folder_id, db)
        else:
            current = None

    trail.reverse()
    breadcrumbs.extend(trail)
    return breadcrumbs


def rename_folder(folder_id: str | uuid.UUID, new_name: str, db: "Session") -> _models.Folder:
    folder = get_folder_by_id(folder_id, db)
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")

    if not new_name or "/" in new_name:
        raise HTTPException(status_code=400, detail="Invalid folder name")

    # Check uniqueness in same parent
    existing = db.query(_models.Folder).filter(
        _models.Folder.parent_folder_id == folder.parent_folder_id,
        _models.Folder.name == new_name,
        _models.Folder.id != folder.id
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="A folder with that name already exists here")

    folder.name = new_name
    db.commit()
    db.refresh(folder)
    return folder


def move_folder(folder_id: str | uuid.UUID, new_parent_folder_id: str | uuid.UUID | None, db: "Session") -> _models.Folder:
    folder = get_folder_by_id(folder_id, db)
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")

    target_parent_uuid = None
    if new_parent_folder_id:
        try:
            target_parent_uuid = uuid.UUID(str(new_parent_folder_id)) if isinstance(new_parent_folder_id, str) else new_parent_folder_id
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Invalid target folder ID")

        target = get_folder_by_id(target_parent_uuid, db)
        if not target:
            raise HTTPException(status_code=404, detail="Target folder not found")

        # Prevent moving folder into itself or its descendants
        check = target
        while check:
            if check.id == folder.id:
                raise HTTPException(status_code=400, detail="Cannot move a folder into its own subtree")
            if check.parent_folder_id:
                check = get_folder_by_id(check.parent_folder_id, db)
            else:
                break

    # Check uniqueness in new parent
    existing = db.query(_models.Folder).filter(
        _models.Folder.parent_folder_id == target_parent_uuid,
        _models.Folder.name == folder.name,
        _models.Folder.id != folder.id
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail="A folder with the same name already exists in the target location")

    folder.parent_folder_id = target_parent_uuid
    db.commit()
    db.refresh(folder)
    return folder


def get_file_by_id(file_id: str, db: "Session") -> _models.File:
    dbfile = db.query(_models.File).filter(_models.File.id == file_id).first()
    if not dbfile:
        raise HTTPException(status_code=404, detail="File not found")
    return dbfile


def rename_file(file_id: str, new_name: str, db: "Session") -> _models.File:
    dbfile = get_file_by_id(file_id, db)

    if not new_name or "/" in new_name:
        raise HTTPException(status_code=400, detail="Invalid file name")

    dbfile.filename = new_name
    db.commit()
    db.refresh(dbfile)
    return dbfile


def move_file(file_id: str, new_parent_folder_id: str | uuid.UUID | None, db: "Session") -> _models.File:
    dbfile = get_file_by_id(file_id, db)

    target_parent_uuid = None
    if new_parent_folder_id:
        try:
            target_parent_uuid = uuid.UUID(str(new_parent_folder_id)) if isinstance(new_parent_folder_id, str) else new_parent_folder_id
        except (ValueError, AttributeError):
            raise HTTPException(status_code=400, detail="Invalid target folder ID")

        target_folder = get_folder_by_id(target_parent_uuid, db)
        if not target_folder:
            raise HTTPException(status_code=404, detail="Target folder not found")

    dbfile.parent_folder_id = target_parent_uuid
    db.commit()
    db.refresh(dbfile)
    return dbfile


def search_by_name(query: str, db: "Session", limit: int = 50):
    """Search folders and files by case-insensitive partial name match."""
    cleaned = (query or "").strip()
    if not cleaned:
        return [], []

    escaped = cleaned.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"

    folders = (
        db.query(_models.Folder)
        .filter(_models.Folder.name.ilike(pattern, escape="\\"))
        .order_by(_models.Folder.name)
        .limit(limit)
        .all()
    )
    files = (
        db.query(_models.File)
        .filter(_models.File.filename.ilike(pattern, escape="\\"))
        .order_by(_models.File.filename)
        .limit(limit)
        .all()
    )
    return folders, files



