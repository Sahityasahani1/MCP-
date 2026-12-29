"""Dataset connector plugin registry [P2.6 / P2.7]."""

from .base import ConnectorRegistry, DatasetConnector
from .openml_connector import OpenMLConnector
from .uci_connector import UCIConnector
from .optional_connectors import ZenodoConnector, DataGovConnector, PapersWithCodeStubConnector


def build_default_connector_registry() -> ConnectorRegistry:
    """Instantiates the standard extra-registry connector suite."""
    return ConnectorRegistry([
        OpenMLConnector(),
        UCIConnector(),
        ZenodoConnector(),
        DataGovConnector(),
        PapersWithCodeStubConnector(),
    ])


__all__ = [
    "ConnectorRegistry",
    "DatasetConnector",
    "OpenMLConnector",
    "UCIConnector",
    "ZenodoConnector",
    "DataGovConnector",
    "PapersWithCodeStubConnector",
    "build_default_connector_registry",
]
