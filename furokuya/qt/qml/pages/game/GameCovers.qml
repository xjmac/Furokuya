import QtQuick
import QtQuick.Controls.Basic
import "../../controls"

// Which game is meant: a row of covers, and a last card for none of them.
Flickable {
    id: list
    objectName: "gameCovers"
    readonly property var says: host.game.values

    contentWidth: width
    contentHeight: cards.y + cards.height + 8
    boundsBehavior: Flickable.StopAtBounds
    clip: true

    function cardOf(name) {
        for (var i = 0; i < covers.count; i++) {
            var card = covers.itemAt(i)
            if (card && card.objectName === name)
                return card
        }
        return null
    }

    Grid {
        id: cards
        x: list.says.margin
        y: list.says.compact ? 26 : 44
        columns: list.says.coverColumns
        columnSpacing: list.says.coverGap
        rowSpacing: 20
        Repeater {
            id: covers
            model: host.game.coversModel
            delegate: Item {
                id: card
                required property var model
                readonly property bool ringed: host.input.showsRing && host.input.focusItem === objectName
                objectName: "game " + model.key
                width: list.says.coverWidth
                height: words.y + words.height

                Rectangle {
                    width: list.says.coverWidth
                    height: list.says.coverHeight
                    color: theme.elevation2
                    Text {
                        anchors.centerIn: parent
                        visible: card.model.row.url === ""
                        text: "×"
                        color: theme.textDisabled
                        font.family: theme.fontFamily
                        font.pixelSize: 96
                        textFormat: Text.PlainText
                    }
                    Cover {
                        anchors.fill: parent
                        address: card.model.row.url
                    }
                    Rectangle {
                        visible: card.ringed
                        anchors.fill: parent
                        anchors.margins: -9
                        color: "transparent"
                        border.width: 4
                        border.color: theme.focus
                    }
                }
                Column {
                    id: words
                    y: list.says.coverHeight + 9
                    width: parent.width
                    GameText {
                        width: parent.width
                        text: card.model.row.name
                        bold: true
                        font.pixelSize: list.says.storySize
                    }
                    GameText {
                        width: parent.width
                        text: card.model.row.note
                        color: theme.textSecondary
                        font.pixelSize: 14
                    }
                }
                TapHandler {
                    onTapped: host.game.clicked(card.model.key, 0, 0)
                }
            }
        }
    }
}
