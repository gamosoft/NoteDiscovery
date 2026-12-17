"""
Column order for a folder opened as a board.

The order is a list of immediate subfolder names in `{folder}/.kanban.json`.
The note scan already skips dotfiles, so the file never appears as a note.
Missing file means "no chosen order": the board falls back to folder name.
"""

import json
import logging
import re
from pathlib import Path
from typing import Optional

from .utils import resolve_vault_folder, validate_path_security

logger = logging.getLogger("uvicorn.error")

FILE_NAME = ".kanban.json"
MAX_COLUMNS = 100
_FORBIDDEN = re.compile(r'[\\/:*?"<>|#\x00-\x1f]')


def valid_column_name(name: str) -> bool:
    """One folder name, not a path and not a dotfile."""
    if not isinstance(name, str):
        return False
    name = name.strip()
    if not name or name != name.strip():
        return False
    if name.startswith('.') or name in ('.', '..'):
        return False
    if name.endswith('.') or name.endswith(' '):
        return False
    if _FORBIDDEN.search(name):
        return False
    return True


def _order_path(notes_dir: str, folder_path: str) -> Optional[Path]:
    """Path of the order file, or None when the folder is not a real vault folder."""
    folder = resolve_vault_folder(notes_dir, folder_path)
    if folder is None:
        return None
    path = folder / FILE_NAME
    if not validate_path_security(notes_dir, path):
        return None
    return path


def read_order(notes_dir: str, folder_path: str) -> Optional[list]:
    """
    Saved column names, or None when the folder has no order file.

    Raises FileNotFoundError when `folder_path` is not a vault folder.
    A missing or unreadable file is "no order", not an error.
    """
    path = _order_path(notes_dir, folder_path)
    if path is None:
        raise FileNotFoundError(folder_path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        logger.warning("Ignoring unreadable board order: %s", path)
        return None
    columns = data.get('columns') if isinstance(data, dict) else None
    if not isinstance(columns, list):
        return None
    return [name for name in columns if valid_column_name(name)]


def write_order(notes_dir: str, folder_path: str, columns: list) -> tuple[bool, str]:
    """Replace the order file. Returns (ok, error_message)."""
    if not isinstance(columns, list) or len(columns) > MAX_COLUMNS:
        return False, "Invalid column list"

    cleaned = []
    for name in columns:
        if not isinstance(name, str):
            return False, "Invalid column name"
        cleaned_name = name.strip()
        if not valid_column_name(cleaned_name) or cleaned_name in cleaned:
            return False, f"Invalid column name: {name}"
        cleaned.append(cleaned_name)

    path = _order_path(notes_dir, folder_path)
    if path is None:
        return False, "Folder not found"

    try:
        path.write_text(
            json.dumps({"columns": cleaned}, indent=2, ensure_ascii=False) + "\n",
            encoding='utf-8',
        )
    except OSError as exc:
        logger.error("Failed to save board order: %s", exc)
        return False, "Failed to save column order"
    _invalidate_scan()
    return True, ""


def delete_order(notes_dir: str, folder_path: str) -> tuple[bool, str]:
    """Remove the order file. The folder and its notes stay where they are."""
    path = _order_path(notes_dir, folder_path)
    if path is None:
        return False, "Folder not found"
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.error("Failed to remove board order: %s", exc)
        return False, "Failed to remove column order"
    _invalidate_scan()
    return True, ""


def _invalidate_scan() -> None:
    """The notes scan records which folders have an order file."""
    from .utils import _scan_cache_invalidate
    _scan_cache_invalidate()


def _parent_and_name(folder_path: str) -> tuple[str, str]:
    folder_path = folder_path.strip('/')
    if '/' not in folder_path:
        return '', folder_path
    parent, name = folder_path.rsplit('/', 1)
    return parent, name


def _mutate(notes_dir: str, parent: str, update) -> None:
    """Edit a parent's order file when it already exists. Never creates one."""
    try:
        columns = read_order(notes_dir, parent)
    except FileNotFoundError:
        return
    if columns is None:
        return
    updated = update(list(columns))
    if updated is None or updated == columns:
        return
    write_order(notes_dir, parent, updated)


def note_folder_moved(notes_dir: str, old_path: str, new_path: str) -> None:
    """Keep a saved order in step with a renamed or moved subfolder."""
    old_parent, old_name = _parent_and_name(old_path)
    new_parent, new_name = _parent_and_name(new_path)
    if not old_name or not new_name:
        return

    if old_parent == new_parent:
        def replace(columns):
            if old_name not in columns:
                if new_name not in columns:
                    columns.append(new_name)
                return columns
            out = []
            for name in columns:
                if name == old_name:
                    if new_name not in out:
                        out.append(new_name)
                elif name != new_name:
                    out.append(name)
            return out

        _mutate(notes_dir, old_parent, replace)
        return

    _mutate(notes_dir, old_parent, lambda columns: [name for name in columns if name != old_name])

    def append(columns):
        if new_name in columns:
            return columns
        columns.append(new_name)
        return columns

    _mutate(notes_dir, new_parent, append)


def note_folder_removed(notes_dir: str, folder_path: str) -> None:
    """Drop a deleted subfolder from its parent's saved order."""
    parent, name = _parent_and_name(folder_path)
    if not name:
        return
    _mutate(notes_dir, parent, lambda columns: [entry for entry in columns if entry != name])
