"""Generic engine that runs a site definition (sources/sites/*.json).

Everything site specific (URLs, regexes, request flow, naming) lives in the JSON.
This file knows nothing about any particular site.
"""
import html
import json
import re
import urllib.parse
from pathlib import Path

from .module_base import RemoteFile, Result, Source, slugify
from .module_net import Session


def clean(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text)).replace("\u200b", "").strip()


def first(pattern, text):
    match = re.search(pattern, text, re.S)
    return match.group(1) if match else ""


class Missing(dict):
    def __missing__(self, key):
        raise RuntimeError(f"template variable not available: {key}")


def fill(template, context):
    return template.format_map(Missing(context))


class JsonSource(Source):
    def __init__(self, spec):
        self.spec = spec
        self.name = spec["name"]
        self.description = spec.get("description", "")
        self.session = Session(spec.get("delay", 0))

    searchable = property(lambda self: "search" in self.spec)

    def list(self, page=1, **filters):
        return self.fetch_list(self.spec["list"], filters, {"page": page})

    def search(self, query, page=1):
        """Results for a text; only runs when asked (the definition's "search" block extends "list")."""
        if not self.searchable:
            raise RuntimeError(f"{self.name} has no search")
        return self.fetch_list({**self.spec["list"], **self.spec["search"]}, {}, {"page": page, "query": query})

    def fetch_list(self, spec, filters, values):
        url = spec["url"]
        for key, part in spec.get("path", {}).items():
            if filters.get(key):
                url += part.replace("{}", urllib.parse.quote(str(filters[key])))
        query = {k: fill(v, values) for k, v in spec.get("query", {}).items()}
        body = self.session.text(f"{url}?{urllib.parse.urlencode(query)}")
        if spec.get("json_field"):
            body = json.loads(body).get(spec["json_field"], "")
        results = []
        for item in re.findall(spec["items"], body, re.S):
            f = {k: first(p, item) for k, p in spec["fields"].items()}
            if f.get("title") and f.get("url"):
                results.append(Result(self.name, clean(f["title"]), urllib.parse.urljoin(spec["url"], html.unescape(f["url"])),
                                      clean(f.get("author", "")), clean(f.get("summary", ""))))
        return results

    def run_steps(self, steps, context):
        body = ""
        for step in steps:
            if "get" in step:
                body = self.session.text(fill(step["get"], context))
            else:
                form = {k: fill(v, context) for k, v in step.get("form", {}).items()}
                body = self.session.text(fill(step["post"], context), form)
            for var, rule in step.get("capture", {}).items():
                source = context[rule["from"]] if isinstance(rule, dict) else body
                context[var] = first(rule["re"] if isinstance(rule, dict) else rule, source)
            for var, field in step.get("json", {}).items():
                context[var] = json.loads(body)[field]
        return body

    def files(self, url):
        spec = self.spec["files"]
        url = url.split("?")[0].rstrip("/")
        context = {"url": url}
        body = self.run_steps(spec["steps"], context)
        title = clean(context.get(spec.get("title_var", ""), ""))
        title = re.sub(spec.get("title_strip", "$^"), "", title) or url.rsplit("/", 1)[-1]
        result = Result(self.name, title, url)
        result.context = context
        if spec.get("unavailable"):  # a page without files that says why ("restricted"): show that
            message = first(spec["unavailable"], body)
            if message and not re.search(spec["items"], body, re.S):
                raise RuntimeError(f"{title}: {clean(message)}")
        files = []
        for item in re.findall(spec["items"], body, re.S):
            f = {k: first(p, item) for k, p in spec["fields"].items()}
            if f.get("id") and f.get("name"):
                platforms = {name for marker, name in spec.get("platforms", {}).items() if marker in item}
                name = urllib.parse.unquote(f["name"]) if spec.get("unquote_name") else f["name"]
                name += spec.get("name_suffix", "")  # for a site that does not put the extension in the page
                files.append(RemoteFile(f["id"], html.unescape(name), clean(f.get("size", "")), platforms))
        return result, files

    def resolve(self, result, file):
        spec = self.spec["resolve"]
        context = {**result.context, "file_id": file.id, "file_name": file.name}
        self.run_steps(spec["steps"], context)
        # a site may leave spaces and such raw in a link; keep what is already %-encoded
        return urllib.parse.quote(html.unescape(context[spec["result"]]), safe=":/?&=%#+@,;~"), {}

    def steps(self, result):
        """The "pipeline" of the definition whose pattern matches the page url (first match wins)."""
        for rule in self.spec.get("pipeline", []):
            if re.search(rule["match"], result.url):
                return rule["steps"]
        return []

    def destination(self, root, result, file):
        if "destination" not in self.spec:
            return super().destination(root, result, file)
        slug = slugify(result.title)
        parts = Path(file.name).suffixes
        suffix = "".join(parts[-2:] if len(parts) > 1 and parts[-2] == ".tar" else parts[-1:])
        return Path(root) / fill(self.spec["destination"], {
            "source": self.name, "slug": slug, "suffix": suffix, "name": file.name})
