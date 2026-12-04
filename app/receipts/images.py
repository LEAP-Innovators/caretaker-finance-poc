"""Store reviewed receipt photographs in the private Azure container when configured."""
import os
import re
from functools import lru_cache

from .. import db
from .reading import LocalImages


@lru_cache(maxsize=1)
def _container(url, client_id, connection_string):
    from azure.identity import ManagedIdentityCredential
    from azure.storage.blob import ContainerClient

    if connection_string:
        return ContainerClient.from_connection_string(connection_string, container_name=url.rstrip('/').rsplit('/', 1)[-1])
    return ContainerClient.from_container_url(url, credential=ManagedIdentityCredential(client_id=client_id))


class BlobImages:
    def __init__(self, container):
        self.container = container

    def _blob(self, key):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
            raise ValueError("Not a photo key")
        return self.container.get_blob_client(f"{key}.jpg")

    def put(self, key, image):
        from azure.core.exceptions import ResourceExistsError
        from azure.storage.blob import ContentSettings

        blob = self._blob(key)
        try:
            blob.upload_blob(image, overwrite=False, content_settings=ContentSettings(content_type="image/jpeg"))
        except ResourceExistsError:
            if blob.download_blob().readall() != image:
                raise

    def get(self, key):
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return self._blob(key).download_blob().readall()
        except ResourceNotFoundError:
            raise FileNotFoundError(key) from None


def images():
    url = os.environ.get("RECEIPT_CONTAINER_URL")
    if url:
        return BlobImages(_container(url, os.environ.get("AZURE_CLIENT_ID"), os.environ.get("RECEIPT_STORAGE_CONNECTION_STRING")))
    return LocalImages(db.photo_dir())
