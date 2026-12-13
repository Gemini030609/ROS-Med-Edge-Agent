from importlib import metadata


class DistributionNotFound(Exception):
    pass


class _Distribution:
    def __init__(self, name: str):
        self._name = name
        self.version = metadata.version(name)


def get_distribution(name: str):
    try:
        return _Distribution(name)
    except metadata.PackageNotFoundError as exc:
        raise DistributionNotFound(name) from exc


def require(name: str):
    return [get_distribution(name)]