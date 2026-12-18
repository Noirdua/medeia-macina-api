from __future__ import annotations

__version__ = "1.0.0"

API_CONFIG_SCHEMA = [
    {"key": "enabled", "label": "Enabled", "type": "bool", "default": False},
    {"key": "host", "label": "Bind host", "type": "string", "default": "0.0.0.0"},
    {"key": "port", "label": "Port", "type": "int", "default": 8765},
    {"key": "token", "label": "Token", "type": "string", "default": "", "secret": True},
    {"key": "instance", "label": "Default Hydrus instance", "type": "string", "default": "rpi"},
    {"key": "frontend", "label": "CLI executes through API", "type": "bool", "default": True},
]
