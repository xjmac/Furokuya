import QtQuick

// The story of the game, or its details, or the older copies Furokuya left.
Column {
    id: story
    objectName: "gameStory"
    required property var scroller
    readonly property var says: host.game.values
    property alias more: moreButton

    GameText {
        objectName: "gameTitle"
        visible: story.says.left !== "copies"
        width: story.width
        text: story.says.title
        bold: true
        font.pixelSize: story.says.titleSize
    }

    Item { width: 1; height: (story.says.compact ? 6 : 10) - 2; visible: facts.visible || runs.visible }

    GameText {
        id: facts
        objectName: "gameFacts"
        visible: story.says.left === "story" && text !== ""
        width: story.width
        text: story.says.facts
        color: theme.textSecondary
        font.pixelSize: story.says.textSize
    }
    Item { width: 1; height: 2; visible: facts.visible && runs.visible }
    GameText {
        id: runs
        objectName: "gameRuns"
        visible: story.says.left === "story" && text !== ""
        width: story.width
        text: story.says.runs
        color: theme.textSecondary
        font.pixelSize: story.says.textSize
    }

    Item { width: 1; height: story.says.compact ? 6 : 10; visible: synopsis.visible }
    GameText {
        id: synopsis
        objectName: "gameSynopsis"
        visible: story.says.left === "story" && text !== ""
        width: story.width
        text: story.says.synopsis
        font.pixelSize: story.says.storySize
        maximumLineCount: story.says.synopsisLines > 0 ? story.says.synopsisLines : 100000
        elide: story.says.synopsisLines > 0 ? Text.ElideRight : Text.ElideNone
    }
    Item { width: 1; height: story.says.compact ? 6 : 10; visible: moreButton.visible }
    GameButton {
        id: moreButton
        x: -6
        visible: story.says.left === "story" && story.says.synopsisButton !== ""
        key: "synopsis"
        row: ({ text: story.says.synopsisButton, look: "canvas", size: 16 })
        scroller: story.scroller
        font.underline: true
        width: story.says.moreWidth
    }

    Item { width: 1; height: story.says.compact ? 8 : 12; visible: story.says.left === "details" }
    Repeater {
        model: story.says.left === "details" ? story.says.details : []
        delegate: Item {
            id: fact
            required property var modelData
            width: story.width
            height: value.implicitHeight + 6
            GameText {
                y: 3
                width: 120
                text: fact.modelData.label
                color: theme.textMuted
                font.pixelSize: story.says.textSize
            }
            GameText {
                id: value
                x: 120
                y: 3
                width: story.width - 120
                text: fact.modelData.value
                font.pixelSize: story.says.textSize
            }
        }
    }

    Repeater {
        model: story.says.left === "copies" ? story.says.copies : []
        delegate: Column {
            id: kind
            required property int index
            required property var modelData
            width: story.width
            topPadding: index ? (story.says.compact ? 12 : 20) : 0
            spacing: 4
            Item {
                width: parent.width
                height: name.implicitHeight
                GameText {
                    id: name
                    width: parent.width - 100
                    text: kind.modelData.title
                    bold: true
                    font.pixelSize: story.says.compact ? 17 : 20
                }
                GameText {
                    anchors.right: parent.right
                    text: kind.modelData.size
                    color: theme.textSecondary
                    font.pixelSize: name.font.pixelSize
                }
            }
            GameText {
                width: parent.width
                text: kind.modelData.text
                font.pixelSize: story.says.textSize
            }
            GameText {
                width: parent.width
                text: kind.modelData.where
                color: theme.textSecondary
                font.pixelSize: 14
            }
        }
    }
}
