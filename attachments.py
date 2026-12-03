#!/usr/bin/env python3
"""Files pasted or dropped into the chat bubble."""
import os
import shutil
import time
from pathlib import Path

ATTACH_DIR = os.path.expanduser("~/.ayra/pet-attachments")

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff",
              ".heic", ".heif", ".webp", ".bmp")


def classify(name):
    ext = os.path.splitext(str(name))[1].lower()
    return "image" if ext in IMAGE_EXTS else "file"


def format_size(size):
    size = max(0, int(size))
    if size < 1024:
        return f"{size} B"
    for unit in ("KB", "MB", "GB"):
        size /= 1024.0
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"


def _sanitise(name):
    """A plain basename: no path separators, nothing that could escape the
    attachment directory. A degenerate name ("", ".", "..") becomes "file"."""
    base = os.path.basename(str(name)).strip().replace("/", "_").replace("\\", "_")
    return base.lstrip(".") or "file"


def unique_path(directory, name, now=None):
    """The first free path for `name` inside `directory`.

    A second drop of the same file must never overwrite the first copy, so the
    name gets a second-resolution stamp and a numeric suffix while a collision
    within the same second remains.
    """
    os.makedirs(directory, exist_ok=True)
    root = os.path.realpath(directory)
    name = _sanitise(name)
    stamp = int(time.time()) if now is None else int(now)
    target = os.path.join(root, f"{stamp}-{name}")
    stem, ext = os.path.splitext(name)
    counter = 2
    while os.path.exists(target):
        target = os.path.join(root, f"{stamp}-{stem}-{counter}{ext}")
        counter += 1
    return target


def _contained(path, directory):
    """The path must sit inside the directory — the final guard before any
    write, so a bad name can never point the app anywhere unexpected."""
    root = os.path.abspath(os.path.expanduser(str(directory)))
    absolute = os.path.abspath(str(path))
    if not absolute.startswith(root.rstrip(os.sep) + os.sep):
        raise ValueError(f"attachment path escapes {root}")
    return absolute


def import_file(source, directory=ATTACH_DIR, now=None):
    """Copy a dropped/pasted file into the attachment directory and return its
    attachment dict. Raises on anything uncopyable (missing path, a directory)
    so the caller can surface an error row instead of half-attaching."""
    source = os.path.expanduser(str(source))
    if not os.path.isfile(source):
        raise ValueError(f"not a file: {source}")
    name = _sanitise(os.path.basename(source))
    target = _contained(unique_path(directory, name, now=now), directory)
    shutil.copy2(source, target)
    size = os.path.getsize(target)
    return {"name": name, "path": target, "kind": classify(name), "size": size}


def save_image_bytes(data, ext="png", directory=ATTACH_DIR, now=None):
    """Write pasted image data to the attachment directory. A screenshot has no
    source file to copy, so it becomes a new file of its own."""
    ext = str(ext or "png").lstrip(".").lower() or "png"
    name = f"pasted-image.{ext}"
    directory = os.path.abspath(os.path.expanduser(str(directory)))
    target = os.path.abspath(unique_path(directory, name, now=now))
    if not target.startswith(directory.rstrip(os.sep) + os.sep):
        raise ValueError(f"attachment path escapes {directory}")
    try:
        payload = bytes(data)
    except TypeError:                     # PyObjC NSData does not always
        payload = bytes(data.bytes())     # implement the buffer protocol
    Path(target).write_bytes(payload)
    size = os.path.getsize(target)
    return {"name": name, "path": target, "kind": "image", "size": size}


def describe(att):
    """The one line the bubble shows for an attachment: name and size."""
    return f"{att['name']} ({format_size(att['size'])})"


def model_note(att, shown=False, earlier=False):
    """The line the model receives for this attachment inside the user message.

    `shown` means the image itself travels with the message (a model that can
    see, see transcript.user_content); `earlier` means it travelled in its own
    turn and is only named now (GLM: a picture goes to the model that sees
    only in the turn it came with). Otherwise the note says what the file is
    and lets the model inspect it with shell tools. Text files it can read
    itself with the read_file tool.
    """
    where = f"{att['path']} ({describe(att)})"
    if att["kind"] == "image":
        if shown:
            return f"[Attached image: {where} — shown below.]"
        if earlier:
            return (f"[Attached image: {where} — seen in an earlier turn; what was said "
                    f"about it then is above.]")
        return (f"[Attached image: {where}. You cannot view images — inspect the "
                f"file with shell tools if you need anything from it.]")
    return f"[Attached file: {where}. Read it with read_file.]"
