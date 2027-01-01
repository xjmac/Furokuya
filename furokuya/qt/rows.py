"""A short list for QML that changes row by row, so what is on the screen stays there."""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Union

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, QPersistentModelIndex, Qt

AnyIndex = Union[QModelIndex, QPersistentModelIndex]
_KEY, _ROW = int(Qt.ItemDataRole.UserRole) + 1, int(Qt.ItemDataRole.UserRole) + 2


class Rows(QAbstractListModel):
    """Every row is a dict with a ``key`` of its own. QML gets ``key`` and ``row``."""

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.rows: List[Dict[str, Any]] = []

    def roleNames(self) -> dict:
        return {_KEY: b"key", _ROW: b"row"}

    def rowCount(self, parent: AnyIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index: AnyIndex, role: int = int(Qt.ItemDataRole.DisplayRole)) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        return row if role == _ROW else row["key"] if role == _KEY else None

    def sync(self, wanted: Sequence[Dict[str, Any]]) -> None:
        """Make the list these rows, with as little change as there can be."""
        nowhere = QModelIndex()
        keys = {row["key"] for row in wanted}
        for index in range(len(self.rows) - 1, -1, -1):
            if self.rows[index]["key"] not in keys:
                self.beginRemoveRows(nowhere, index, index)
                del self.rows[index]
                self.endRemoveRows()
        for index, row in enumerate(wanted):
            at = next((i for i in range(index, len(self.rows)) if self.rows[i]["key"] == row["key"]), None)
            if at is None:
                self.beginInsertRows(nowhere, index, index)
                self.rows.insert(index, row)
                self.endInsertRows()
                continue
            if at != index:
                self.beginMoveRows(nowhere, at, at, nowhere, index)
                self.rows.insert(index, self.rows.pop(at))
                self.endMoveRows()
            if self.rows[index] != row:
                self.rows[index] = row
                self.dataChanged.emit(self.index(index, 0), self.index(index, 0), [_ROW])
