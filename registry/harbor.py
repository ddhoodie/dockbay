"""Thin client for the Harbor v2 REST API.

Harbor is the source of truth for projects (namespaces), repositories, artifacts and tags.
Every request is authenticated with HTTP Basic Auth using the Harbor admin account from
`HARBOR_USER` / `HARBOR_PASSWORD`.
"""

import base64
import gzip
import hashlib
import io
import json
import logging
import tarfile
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10
PAGE_SIZE = 100
MAX_PAGES = 50

ROLE_PROJECT_ADMIN = 1
ROLE_DEVELOPER = 2
OFFICIAL_PROJECT = "library"


class HarborError(Exception):
    pass


class HarborNotFound(HarborError):
    pass


class HarborConflict(HarborError):
    pass


def _authorization():
    credentials = f"{settings.HARBOR_USER}:{settings.HARBOR_PASSWORD}".encode()
    return "Basic " + base64.b64encode(credentials).decode()


def _error_message(error):
    try:
        errors = json.load(error).get("errors") or []
        return "; ".join(item.get("message", "") for item in errors) or str(error.reason)
    except (ValueError, AttributeError):
        return str(error.reason)


def _call(method, path, query=None, body=None):
    url = f"{settings.HARBOR_URL.rstrip('/')}/api/v2.0{path}"
    if query:
        url += "?" + urlencode(query)
    headers = {"Accept": "application/json", "Authorization": _authorization()}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read()
    except HTTPError as error:
        message = _error_message(error)
        logger.warning("Harbor %s %s failed status=%s message=%s", method, path, error.code, message)
        if error.code == 404:
            raise HarborNotFound(message) from error
        if error.code == 409:
            raise HarborConflict(message) from error
        raise HarborError(message) from error
    except (URLError, TimeoutError, ValueError) as error:
        logger.warning("Harbor %s %s unreachable error=%s", method, path, error)
        raise HarborError(str(getattr(error, "reason", error))) from error
    try:
        return json.loads(raw) if raw else None
    except ValueError as error:
        raise HarborError("Harbor returned invalid JSON.") from error


def _list(path, query=None):
    items = []
    for page in range(1, MAX_PAGES + 1):
        batch = _call("GET", path, {**(query or {}), "page": page, "page_size": PAGE_SIZE}) or []
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
    return items


def _repository_path(project, repository):
    # Harbor expects slashes inside the repository name to be double-encoded.
    encoded = quote(quote(repository, safe=""), safe="")
    return f"/projects/{quote(project, safe='')}/repositories/{encoded}"


def _split(full_name):
    project, _, repository = full_name.partition("/")
    return project, repository


# ---- projects --------------------------------------------------------------------------


def _is_public(project):
    return str((project.get("metadata") or {}).get("public", "false")).lower() == "true"


def get_project(name):
    project = _call("GET", f"/projects/{quote(name, safe='')}")
    return {"name": project["name"], "public": _is_public(project)}


def list_projects(public_only=False):
    query = {"public": "true"} if public_only else None
    return [
        {"name": project["name"], "public": _is_public(project)}
        for project in _list("/projects", query)
    ]


def create_project(name, public):
    _call(
        "POST",
        "/projects",
        body={"project_name": name, "metadata": {"public": "true" if public else "false"}},
    )


def set_project_public(name, public):
    _call(
        "PUT",
        f"/projects/{quote(name, safe='')}",
        body={"metadata": {"public": "true" if public else "false"}},
    )


def delete_project(name):
    """Harbor refuses to delete a project that still has repositories, so empty it first."""
    for repository in list_repositories(name):
        delete_repository(name, repository["name"])
    _call("DELETE", f"/projects/{quote(name, safe='')}")


def add_project_member(project, username, role_id=ROLE_DEVELOPER):
    _call(
        "POST",
        f"/projects/{quote(project, safe='')}/members",
        body={"role_id": role_id, "member_user": {"username": username}},
    )


# ---- users -----------------------------------------------------------------------------


def _user_id(username):
    for user in _call("GET", "/users/search", {"username": username, "page_size": PAGE_SIZE}) or []:
        if user["username"] == username:
            return user["user_id"]
    raise HarborNotFound(f"Harbor user {username} does not exist.")


def provision_user(username, email, password, is_admin=False):
    """Create (or update the password of) the Harbor user and give them their own project.

    Administrators are also added as ProjectAdmin of the official `library` project so
    their `docker push` to official repositories works directly against Harbor.
    Safe to call repeatedly, so it also repairs accounts that do not exist in Harbor yet.
    """
    try:
        _call(
            "POST",
            "/users",
            body={
                "username": username,
                "email": email or f"{username}@dockbay.local",
                "realname": username,
                "password": password,
            },
        )
    except HarborConflict:
        _call("PUT", f"/users/{_user_id(username)}/password", body={"new_password": password})
    try:
        create_project(username, public=False)
    except HarborConflict:
        pass
    try:
        add_project_member(username, username, ROLE_PROJECT_ADMIN)
    except HarborConflict:
        pass
    if is_admin:
        try:
            add_project_member(OFFICIAL_PROJECT, username, ROLE_PROJECT_ADMIN)
        except HarborConflict:
            pass


# ---- repositories ----------------------------------------------------------------------


def _repository(item):
    project, name = _split(item["name"])
    return {
        "project": project,
        "name": name,
        "description": item.get("description", ""),
        "pull_count": item.get("pull_count", 0),
        "artifact_count": item.get("artifact_count", 0),
    }


def list_repositories(project):
    return [
        _repository(item)
        for item in _list(f"/projects/{quote(project, safe='')}/repositories")
    ]


def get_repository(project, name):
    return _repository(_call("GET", _repository_path(project, name)))


def set_repository_description(project, name, description):
    _call("PUT", _repository_path(project, name), body={"description": description})


def delete_repository(project, name):
    _call("DELETE", _repository_path(project, name))


def _registry_token(project, name):
    query = urlencode(
        {"service": "harbor-registry", "scope": f"repository:{project}/{name}:push,pull"}
    )
    url = f"{settings.HARBOR_URL.rstrip('/')}/service/token?{query}"
    request = Request(
        url,
        headers={"Accept": "application/json", "Authorization": _authorization()},
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            payload = json.load(response)
    except (HTTPError, URLError, TimeoutError, ValueError) as error:
        logger.warning("Harbor token request failed project=%s name=%s error=%s", project, name, error)
        raise HarborError(str(getattr(error, "reason", error))) from error
    token = payload.get("token") or payload.get("access_token")
    if not token:
        raise HarborError("Harbor did not return a registry token.")
    return token


def _registry_call(method, path, token, data=None, headers=None):
    base = settings.HARBOR_URL.rstrip("/")
    url = path if path.startswith("http") else f"{base}{path}"
    request_headers = {"Authorization": f"Bearer {token}", **(headers or {})}
    request = Request(url, data=data, method=method, headers=request_headers)
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, dict(response.headers.items())
    except HTTPError as error:
        message = _error_message(error)
        logger.warning(
            "Harbor registry %s %s failed status=%s message=%s",
            method,
            path,
            error.code,
            message,
        )
        if error.code == 404:
            raise HarborNotFound(message) from error
        if error.code == 409:
            raise HarborConflict(message) from error
        raise HarborError(message) from error
    except (URLError, TimeoutError, ValueError) as error:
        logger.warning("Harbor registry %s %s unreachable error=%s", method, path, error)
        raise HarborError(str(getattr(error, "reason", error))) from error


def _upload_blob(project, name, token, blob, digest):
    _, headers = _registry_call(
        "POST",
        f"/v2/{quote(project, safe='')}/{quote(name, safe='/')}/blobs/uploads/",
        token,
    )
    location = next(
        (value for key, value in headers.items() if key.lower() == "location"),
        "",
    )
    if not location:
        raise HarborError("Harbor did not return an upload location.")
    parsed = urlparse(location)
    separator = "&" if parsed.query else "?"
    upload_path = f"{parsed.path}{'?' + parsed.query if parsed.query else ''}{separator}{urlencode({'digest': digest})}"
    _registry_call(
        "PUT",
        upload_path,
        token,
        data=blob,
        headers={"Content-Type": "application/octet-stream"},
    )


def _empty_layer():
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w"):
        pass
    raw_tar = tar_buffer.getvalue()
    gz_buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=gz_buffer, mode="wb", mtime=0) as gz:
        gz.write(raw_tar)
    return raw_tar, gz_buffer.getvalue()


def create_repository(project, name, tag="latest", description=""):
    """Create a Harbor repository by pushing a minimal empty OCI image."""
    raw_tar, layer_bytes = _empty_layer()
    diff_id = "sha256:" + hashlib.sha256(raw_tar).hexdigest()
    layer_digest = "sha256:" + hashlib.sha256(layer_bytes).hexdigest()
    config_bytes = json.dumps(
        {
            "architecture": "amd64",
            "os": "linux",
            "config": {},
            "rootfs": {"type": "layers", "diff_ids": [diff_id]},
        }
    ).encode()
    config_digest = "sha256:" + hashlib.sha256(config_bytes).hexdigest()
    manifest_bytes = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": config_digest,
                "size": len(config_bytes),
            },
            "layers": [
                {
                    "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "digest": layer_digest,
                    "size": len(layer_bytes),
                }
            ],
        }
    ).encode()

    token = _registry_token(project, name)
    _upload_blob(project, name, token, layer_bytes, layer_digest)
    _upload_blob(project, name, token, config_bytes, config_digest)
    _registry_call(
        "PUT",
        f"/v2/{quote(project, safe='')}/{quote(name, safe='/')}/manifests/{quote(tag, safe='')}",
        token,
        data=manifest_bytes,
        headers={"Content-Type": "application/vnd.oci.image.manifest.v1+json"},
    )
    if description:
        set_repository_description(project, name, description)


# ---- artifacts and tags ----------------------------------------------------------------


def list_artifacts(project, name):
    artifacts = []
    for item in _list(
        f"{_repository_path(project, name)}/artifacts",
        {"with_tag": "true", "with_label": "false"},
    ):
        attrs = item.get("extra_attrs") or {}
        artifacts.append(
            {
                "digest": item["digest"],
                "size": item.get("size", 0),
                "os": attrs.get("os", ""),
                "architecture": attrs.get("architecture", ""),
                "push_time": item.get("push_time", ""),
                "tags": sorted(tag["name"] for tag in item.get("tags") or []),
            }
        )
    return artifacts


def delete_tag(project, name, digest, tag):
    _call(
        "DELETE",
        f"{_repository_path(project, name)}/artifacts/{quote(digest, safe='')}"
        f"/tags/{quote(tag, safe='')}",
    )
