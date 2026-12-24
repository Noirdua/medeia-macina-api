"""Versioned public SDK boundary for Medeia-Macina plugins.

Plugins should import supported core symbols from PluginCore.api rather
than reaching into internal SYS.* or medeia_api.* modules directly.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from API import HTTP as http
from PluginCore.backend_base import BackendBase
from PluginCore.backend_registry import (
    get_backend_instance,
    get_or_create_registry,
    list_configured_backend_names,
)
from PluginCore.base import Plugin, SearchResult
from PluginCore.registry import (
    get_plugin,
    get_plugin_class,
    list_plugins,
    register_plugin,
)
from SYS import (
    config,
    logger,
    metadata,
    models,
    rich_display,
    utils,
)
from SYS.config import default_store_plugin

PLUGIN_API_VERSION: int = 1
SUPPORTED_PLUGIN_API_VERSIONS: tuple[int, ...] = (1,)

StorageBackend = BackendBase
get_backend = get_backend_instance


def is_supported_plugin_api_version(version: Any) -> bool:
    """Return True when version is a supported integer plugin API version."""
    if isinstance(version, bool) or not isinstance(version, int):
        return False
    return version in SUPPORTED_PLUGIN_API_VERSIONS


class PipelineContext:
    """Stable facade over pipeline execution state for plugins."""

    @staticmethod
    def _state():
        from SYS import pipeline_state
        return pipeline_state

    def emit(self, obj: Any) -> None:
        self._state().emit(obj)

    def emit_list(self, objects: List[Any]) -> None:
        self._state().emit_list(objects)

    def print_if_visible(self, *args: Any, file: Any = None, **kwargs: Any) -> None:
        self._state().print_if_visible(*args, file=file, **kwargs)

    def store_value(self, key: str, value: Any) -> None:
        self._state().store_value(key, value)

    def load_value(self, key: str, default: Any = None) -> Any:
        return self._state().load_value(key, default)

    def get_value(self, key: str, default: Any = None) -> Any:
        return self._state().load_value(key, default)

    def get_stage_context(self) -> Any:
        return self._state().get_stage_context()

    def set_stage_context(self, context: Any) -> None:
        self._state().set_stage_context(context)

    def get_live_progress(self) -> Any:
        return self._state().get_live_progress()

    def set_live_progress(self, progress_ui: Any) -> None:
        self._state().set_live_progress(progress_ui)

    def suspend_live_progress(self) -> Any:
        return self._state().suspend_live_progress()

    def get_progress_event_callback(self) -> Any:
        return self._state().get_progress_event_callback()

    def set_progress_event_callback(self, callback: Any) -> None:
        self._state().set_progress_event_callback(callback)

    def is_background_job(self) -> bool:
        return bool(self._state().is_background_job())

    def set_background_job(self, value: bool = True) -> None:
        self._state().set_background_job(value)

    def request_pipeline_stop(self, *, reason: str = "", exit_code: int = 0) -> None:
        self._state().request_pipeline_stop(reason=reason, exit_code=exit_code)

    def get_pipeline_stop(self) -> Optional[Dict[str, Any]]:
        return self._state().get_pipeline_stop()

    def clear_pipeline_stop(self) -> None:
        self._state().clear_pipeline_stop()

    def get_last_result_items(self) -> List[Any]:
        return self._state().get_last_result_items()

    def get_last_selectable_result_items(self) -> List[Any]:
        return self._state().get_last_selectable_result_items()

    def get_last_result_table(self) -> Any:
        return self._state().get_last_result_table()

    def get_display_table(self) -> Any:
        return self._state().get_display_table()

    def get_last_result_subject(self) -> Any:
        return self._state().get_last_result_subject()

    def set_last_result_table(self, *args: Any, **kwargs: Any) -> None:
        self._state().set_last_result_table(*args, **kwargs)

    def set_last_result_table_overlay(self, *args: Any, **kwargs: Any) -> None:
        self._state().set_last_result_table_overlay(*args, **kwargs)

    def set_last_result_items_only(self, *args: Any, **kwargs: Any) -> None:
        self._state().set_last_result_items_only(*args, **kwargs)

    def get_current_stage_table(self) -> Any:
        return self._state().get_current_stage_table()

    def set_current_stage_table(self, *args: Any, **kwargs: Any) -> None:
        self._state().set_current_stage_table(*args, **kwargs)

    def set_pending_pipeline_tail(self, *args: Any, **kwargs: Any) -> None:
        self._state().set_pending_pipeline_tail(*args, **kwargs)

    def get_pending_pipeline_tail(self) -> Any:
        return self._state().get_pending_pipeline_tail()

    def get_pending_pipeline_source(self) -> Any:
        return self._state().get_pending_pipeline_source()

    def clear_pending_pipeline_tail(self) -> None:
        self._state().clear_pending_pipeline_tail()

    def get_search_query(self) -> Optional[str]:
        return self._state().get_search_query()

    def set_search_query(self, query: Optional[str]) -> None:
        self._state().set_search_query(query)

    def set_result_message(self, message: str) -> None:
        self._state().set_result_message(message)

    def get_result_message(self) -> Any:
        return self._state().get_result_message()

    def get_emitted_items(self) -> List[Any]:
        return self._state().get_emitted_items()

    def clear_emits(self) -> None:
        self._state().clear_emits()

    def trigger_ui_library_refresh(self, *args: Any, **kwargs: Any) -> None:
        self._state().trigger_ui_library_refresh(*args, **kwargs)


pipeline_context = PipelineContext()

__all__ = [
    "PLUGIN_API_VERSION",
    "SUPPORTED_PLUGIN_API_VERSIONS",
    "is_supported_plugin_api_version",
    "Plugin",
    "SearchResult",
    "BackendBase",
    "StorageBackend",
    "get_plugin",
    "get_plugin_class",
    "list_plugins",
    "register_plugin",
    "get_backend",
    "get_backend_instance",
    "get_or_create_registry",
    "list_configured_backend_names",
    "default_store_plugin",
    "logger",
    "config",
    "utils",
    "http",
    "metadata",
    "models",
    "rich_display",
    "PipelineContext",
    "pipeline_context",
]
