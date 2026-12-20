"""Contract every download source implements. Sources never touch the UI."""
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Result:
    source: str
    title: str
    url: str
    author: str = ""
    summary: str = ""
    context: dict = field(default_factory=dict)


@dataclass
class RemoteFile:
    id: str
    name: str
    size: str = ""
    platforms: set = field(default_factory=set)


def slugify(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "untitled"


class Source:
    """Subclass, set `name`, and expose the class as SOURCE in its module."""

    name = ""
    description = ""

    def list(self, **filters):
        """Browse/search. Returns a list of Result."""
        raise NotImplementedError

    def files(self, url):
        """Downloadable files of one page. Returns (Result, [RemoteFile])."""
        raise NotImplementedError

    def resolve(self, result, file):
        """Direct download URL (plus headers dict) for one file."""
        raise NotImplementedError

    def destination(self, root, result, file):
        """Where the file is saved and what it is called. Override to rename."""
        suffix = Path(file.name).suffix
        return Path(root) / "downloads" / self.name / slugify(result.title) / f"{slugify(result.title)}{suffix}"

    def fetch(self, root, result, file, progress=None):
        """Resolve, download and save one file where `destination` says. Returns the saved path."""
        url, headers = self.resolve(result, file)
        return self.session.download(url, self.destination(root, result, file), headers, progress)
