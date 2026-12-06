"""
TaskPilot File Organizer - Native Windows Folder Picker
-------------------------------------------------------
Invokes the Windows native folder browser dialog via Tkinter.
When used in FastAPI `def` endpoints, Starlette automatically runs
this in a background threadpool without blocking the async event loop.
Also provides discovery of standard user quick-access folders.
"""

import os
from pathlib import Path
from typing import Tuple, Optional, List
from .schemas import QuickFolder


def pick_folder_native() -> Tuple[bool, Optional[str], str]:
    """
    Spawns Tkinter folder dialog on top of active desktop windows.
    Returns: (selected: bool, path: Optional[str], message: str)
    """
    root = None
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        # Bring dialog to the very front of desktop windows
        root.attributes("-topmost", True)

        # Initial directory hint (user's home directory or Downloads)
        initial_dir = str(Path.home())
        downloads_dir = Path.home() / "Downloads"
        if downloads_dir.exists():
            initial_dir = str(downloads_dir)

        selected_path = filedialog.askdirectory(
            parent=root,
            title="Select Folder to Organize - TaskPilot",
            initialdir=initial_dir,
            mustexist=True,
        )

        if selected_path:
            norm_path = os.path.normpath(selected_path)
            return True, norm_path, "Folder selected successfully."
        else:
            return False, None, "Folder selection was cancelled."

    except Exception as exc:
        return False, None, f"Native folder picker could not be opened: {str(exc)}"
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass


def get_quick_access_folders() -> List[QuickFolder]:
    """
    Resolves standard personal user folders (Downloads, Documents, Desktop)
    available on the current Windows installation.
    """
    home = Path.home()

    candidates = [
        ("downloads", "Downloads", home / "Downloads"),
        ("documents", "Documents", home / "Documents"),
        ("desktop", "Desktop", home / "Desktop"),
        ("pictures", "Pictures", home / "Pictures"),
        ("music", "Music", home / "Music"),
        ("videos", "Videos", home / "Videos"),
    ]

    quick_folders = []
    for fid, name, path_obj in candidates:
        exists = path_obj.exists() and path_obj.is_dir()
        quick_folders.append(
            QuickFolder(
                id=fid,
                name=name,
                path=str(path_obj.resolve()) if exists else str(path_obj),
                exists=exists,
            )
        )

    return quick_folders
