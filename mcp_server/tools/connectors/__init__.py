"""Dataset connector plugin registry [P2.6 / P2.7]."""

from .base import ConnectorRegistry, DatasetConnector
from .openml_connector import OpenMLConnector
from .uci_connector import UCIConnector

__all__ = [
    "ConnectorRegistry",
    "DatasetConnector",
    "OpenMLConnector",
    "UCIConnector",
]
