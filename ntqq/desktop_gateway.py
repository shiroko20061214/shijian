"""Desktop gateway extensions for legacy callers."""
from pathlib import Path

from .history_client import HistoryClient, LABEL


class Gateway(HistoryClient):
    def database_key(self, path):
        value = self._call("request_decrypt_key", db_path=str(Path(path).resolve()))
        if isinstance(value, dict):
            value = next((value.get(k) for k in ("db_key","dbKey","key") if value.get(k)), None)
        if not isinstance(value, str) or not value or len(value)>512 or "\x00" in value:
            raise ValueError("接口未返回可用的数据库密钥。")
        return value

    def _timeout(self, action):
        return 60 if action=="request_decrypt_key" else super()._timeout(action)


