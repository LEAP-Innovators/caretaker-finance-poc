"""Where SAFE keeps the original files: a private Azure Blob container when set, else a folder on this machine.

    SAFE_CONTAINER_URL                  https://<account>.blob.core.windows.net/<container>: the hosted app reaches it
                                        with its managed identity (AZURE_CLIENT_ID), as receipt photos do
    SAFE_STORAGE_CONNECTION_STRING      instead of the identity, a connection string (Azurite, or a storage account key)
    SAFE_DIR                            the local folder when no container is set (data/safe)

A file's key is its document id plus its own extension; files are never overwritten.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from .. import db

KEY = re.compile(r"safe_[a-f0-9]{10}\.(pdf|md|txt)")


def _check(key: str) -> str:
    if not KEY.fullmatch(key):
        raise ValueError("not a SAFE file key")
    return key


class LocalFiles:
    def __init__(self, folder: Path):
        self.folder = folder

    def put(self, key: str, data: bytes, media_type: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / _check(key)
        if path.exists():
            if path.read_bytes() != data:
                raise FileExistsError(key)
            return
        partial = path.with_suffix(path.suffix + ".part")
        partial.write_bytes(data)
        partial.replace(path)

    def get(self, key: str) -> bytes:
        return (self.folder / _check(key)).read_bytes()

    def delete(self, key: str) -> None:
        (self.folder / _check(key)).unlink(missing_ok=True)


@lru_cache(maxsize=1)
def _container(url: str, client_id: str | None, connection_string: str | None):
    from azure.storage.blob import ContainerClient

    if connection_string:
        return ContainerClient.from_connection_string(connection_string,
                                                      container_name=url.rstrip("/").rsplit("/", 1)[-1])
    from azure.identity import ManagedIdentityCredential

    return ContainerClient.from_container_url(url, credential=ManagedIdentityCredential(client_id=client_id))


class BlobFiles:
    def __init__(self, container):
        self.container = container

    def put(self, key: str, data: bytes, media_type: str) -> None:
        from azure.core.exceptions import ResourceExistsError
        from azure.storage.blob import ContentSettings

        blob = self.container.get_blob_client(_check(key))
        try:
            blob.upload_blob(data, overwrite=False, content_settings=ContentSettings(content_type=media_type))
        except ResourceExistsError:
            if blob.download_blob().readall() != data:
                raise FileExistsError(key) from None

    def get(self, key: str) -> bytes:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return self.container.get_blob_client(_check(key)).download_blob().readall()
        except ResourceNotFoundError:
            raise FileNotFoundError(key) from None

    def delete(self, key: str) -> None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            self.container.get_blob_client(_check(key)).delete_blob()
        except ResourceNotFoundError:
            pass


def where() -> str:
    """"azure" or "local", for /health."""
    return "azure" if os.environ.get("SAFE_CONTAINER_URL", "").strip() else "local"


def files() -> LocalFiles | BlobFiles:
    url = os.environ.get("SAFE_CONTAINER_URL", "").strip()
    if url:
        return BlobFiles(_container(url, os.environ.get("AZURE_CLIENT_ID"),
                                    os.environ.get("SAFE_STORAGE_CONNECTION_STRING")))
    return LocalFiles(db.path("SAFE_DIR", "data/safe"))
