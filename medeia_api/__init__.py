from __future__ import annotations

__version__ = "1.0.0"

API_CONFIG_SCHEMA = [
    {"key": "host", "label": "Bind host", "type": "string", "default": "127.0.0.1"},
    {"key": "port", "label": "Port", "type": "int", "default": 8765},
    {"key": "token", "label": "Token", "type": "string", "default": "", "secret": True},
]
