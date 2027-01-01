import QtQuick
import QtQuick.Controls.Basic
import "../column"

// A step on the way to a fix: cards to choose from, or an advice with its steps. Every part knows its place.
Flickable {
    id: list
    objectName: "gamePanel"
    readonly property var says: host.game.values

    contentWidth: width
    contentHeight: says.panelHeight
    boundsBehavior: Flickable.StopAtBounds
    flickableDirection: Flickable.VerticalFlick
    clip: true

    function cardOf(name) {
        for (var i = 0; i < parts.count; i++) {
            var part = parts.itemAt(i)
            if (part && "game " + part.row.key === name)
                return part
        }
        return null
    }

    // What a part asks of its page.
    QtObject {
        id: asker
        readonly property string focusKey: host.input.showsRing && host.input.focusItem.startsWith("game ") ? host.input.focusItem.slice(5) : ""
        function press(key) {
            host.game.clicked(key, 0, 0)
        }
    }

    Repeater {
        id: parts
        model: host.game.panelModel
        delegate: PagePart {
            required property var model
            view: asker
            row: model.row
            lake: false
        }
    }

    ScrollBar.vertical: ScrollBar {
        id: bar
        policy: ScrollBar.AsNeeded
        contentItem: Rectangle {
            implicitWidth: 8
            radius: 4
            visible: bar.size < 1
            color: bar.hovered || bar.pressed ? theme.textDisabled : theme.elevation3
        }
    }
}
