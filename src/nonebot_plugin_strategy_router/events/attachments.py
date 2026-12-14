from dataclasses import replace

from ..types import Attachment

# Metadata such as mentions and replies stays in Message, never in the model view.
IGNORED = {"at", "mention", "mention_all", "reply", "quote", "reference"}
KINDS = {
    "record": "audio",
    "voice": "audio",
    "img": "image",
    "picture": "image",
    "document": "file",
}


def inspect_segments(message):
    return tuple(
        Attachment(i, KINDS.get(s.type, s.type), s)
        for i, s in enumerate(message)
        if not s.is_text() and s.type not in IGNORED
    )


def accepts(spec, attachments):
    for ref in attachments:
        data = ref.segment.data
        if ref.kind not in spec.accepts:
            return False
        if spec.max_bytes is not None:
            size = data.get("size", data.get("file_size"))
            if not isinstance(size, int) or not 0 <= size <= spec.max_bytes:
                return False
        if spec.formats:
            fmt = data.get("mime_type") or data.get("format")
            if fmt not in spec.formats:
                return False
    return True


def expired(refs, now):
    for ref in refs:
        timestamp = ref.segment.data.get("expires_at")
        if timestamp is not None:
            try:
                if not float(timestamp) > now:
                    return True
            except (TypeError, ValueError):
                return True
    return False


def previous(refs):
    return tuple(replace(r, previous=True) for r in refs)
