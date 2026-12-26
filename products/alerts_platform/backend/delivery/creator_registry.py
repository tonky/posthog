"""Import-light registries for alerts_platform hooks registered during AppConfig.ready()."""

from products.alerts_platform.backend.facade.contracts import LinkedHogFunctionRetirer, SourceAlertCreator, SourceKind

_creators: dict[SourceKind, SourceAlertCreator] = {}
_linked_hog_function_retirer: LinkedHogFunctionRetirer | None = None


def register_creator(source: SourceKind, lookup: SourceAlertCreator) -> None:
    registered = _creators.get(source)
    if registered is not None and registered is not lookup:
        raise RuntimeError(f"A different creator lookup is already registered for {source} alerts.")
    _creators[source] = lookup


def register_linked_hog_function_retirer(retirer: LinkedHogFunctionRetirer) -> None:
    global _linked_hog_function_retirer
    if _linked_hog_function_retirer is not None and _linked_hog_function_retirer is not retirer:
        raise RuntimeError("A different HogFunction retirer is already registered.")
    _linked_hog_function_retirer = retirer


def get_linked_hog_function_retirer() -> LinkedHogFunctionRetirer | None:
    return _linked_hog_function_retirer
