"""Storage backend implementations (lazily loaded per backend)."""

import importlib

_PROVIDERS = {
    'FilesystemStore': '.filesystem',
    'MemoryStore': '.memory',
    'S3Store': '.s3',
    'AzureBlobStore': '.azure',
}

__all__ = list(_PROVIDERS)


def __getattr__(name: str):
    """Lazily import a store provider class on first attribute access."""
    module_name = _PROVIDERS.get(name)
    if module_name is None:
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
    module = importlib.import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """List exported store provider names alongside module globals."""
    return sorted(set(globals()) | set(__all__))
