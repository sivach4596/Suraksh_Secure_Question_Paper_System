from pathlib import Path
import os
import tempfile

import httpx

from ..config import settings


class SecureObjectStorage:
    """Supabase Storage for encrypted question papers."""

    def __init__(self):
        self.bucket = settings.supabase_bucket
        self.local_mode = settings.app_env == "development" and not settings.use_supabase_storage
        self.local_root = (
            Path(settings.storage_dir) / "local_objects" / self.bucket
        ).resolve()
        self.base_url = (
            f"{settings.supabase_url.rstrip('/')}/storage/v1/object"
            if settings.supabase_url
            else ""
        )

        self.headers = {}
        if not self.local_mode:
            if not settings.supabase_url or not settings.supabase_key:
                raise RuntimeError("Supabase Storage is not configured (set SUPABASE_URL and SUPABASE_KEY).")
            self.headers = {
                "Authorization": f"Bearer {settings.supabase_key}",
                "apikey": settings.supabase_key,
            }

    def _local_path(self, object_name: str) -> Path:
        if "\\" in object_name:
            raise ValueError("Invalid storage object name.")
        path = (self.local_root / object_name).resolve()
        if path != self.local_root and self.local_root not in path.parents:
            raise ValueError("Invalid storage object name.")
        return path

    @property
    def mode(self):
        return "local-filesystem" if self.local_mode else "supabase-storage"

    def put(
        self,
        object_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ):
        if self.local_mode:
            path = self._local_path(object_name)
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
            try:
                with os.fdopen(descriptor, "wb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, path)
            except Exception:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                Path(temporary).unlink(missing_ok=True)
                raise
            return f"local://{self.bucket}/{object_name}"

        url = f"{self.base_url}/{self.bucket}/{object_name}"

        response = httpx.post(
            url,
            headers={
                **self.headers,
                "Content-Type": content_type,
                "x-upsert": "true",
            },
            content=data,
            timeout=30.0,
        )

        response.raise_for_status()

        return f"supabase://{self.bucket}/{object_name}"

    def get(self, object_name: str) -> bytes:
        if self.local_mode:
            return self._local_path(object_name).read_bytes()

        url = f"{self.base_url}/{self.bucket}/{object_name}"

        response = httpx.get(
            url,
            headers=self.headers,
            timeout=30.0,
        )

        response.raise_for_status()

        return response.content

    def get_reference(self, reference: str) -> bytes:
        """Read only references belonging to this configured storage bucket."""
        prefix = f"{self.mode.split('-')[0]}://{self.bucket}/"
        if not isinstance(reference, str) or not reference.startswith(prefix):
            raise ValueError("Unsupported storage reference.")
        return self.get(reference[len(prefix):])

    def delete(self, object_name: str):
        if self.local_mode:
            self._local_path(object_name).unlink(missing_ok=True)
            return

        url = f"{self.base_url}/{self.bucket}"

        response = httpx.request(
            "DELETE",
            url,
            headers={
                **self.headers,
                "Content-Type": "application/json",
            },
            json={"prefixes": [object_name]},
            timeout=30.0,
        )

        response.raise_for_status()
