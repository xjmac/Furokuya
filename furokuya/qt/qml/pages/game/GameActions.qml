import QtQuick
import "../../controls"

// What can be done with the game, or the steps of the patch while it is applied.
Column {
    id: side
    objectName: "gameActions"
    required property var scroller
    readonly property var says: host.game.values
    property alias buttons: actions

    Grid {
        id: grid
        visible: !side.says.running
        columns: side.says.columns
        columnSpacing: 8
        rowSpacing: 8
        Repeater {
            id: actions
            model: host.game.actionsModel
            delegate: GameButton {
                id: action
                required property var model
                key: model.key
                row: model.row.switch ? Object.assign({}, model.row, { text: "", note: "" }) : model.row
                scroller: side.scroller
                startsLeft: true
                width: (side.says.actions + 8) / side.says.columns - 8
                height: 51
                Accessible.name: model.row.text

                Item {
                    anchors.fill: parent
                    visible: action.model.row.switch
                    Column {
                        x: 14
                        anchors.verticalCenter: parent.verticalCenter
                        GameText {
                            text: action.model.row.text
                            bold: true
                            wrapMode: Text.NoWrap
                            font.pixelSize: 15
                        }
                        GameText {
                            objectName: action.model.row.switch ? "gameLunaSays" : ""
                            visible: text !== ""
                            text: action.model.row.switch ? action.model.row.note : ""
                            color: theme.textMuted
                            wrapMode: Text.NoWrap
                            font.pixelSize: 12
                        }
                    }
                    Rectangle {
                        width: 44
                        height: 24
                        radius: 12
                        anchors.right: parent.right
                        anchors.rightMargin: 16
                        anchors.verticalCenter: parent.verticalCenter
                        color: action.model.row.on ? theme.primary : theme.track
                        Rectangle {
                            width: 24
                            height: 24
                            radius: 12
                            x: action.model.row.on ? 20 : 0
                            color: theme.textPrimary
                            Behavior on x { NumberAnimation { duration: 120; easing.type: Easing.OutCubic } }
                        }
                    }
                }
            }
        }
    }

    Repeater {
        model: host.game.stepsModel
        delegate: Item {
            id: step
            required property var model
            readonly property var row: model.row
            width: side.width
            height: side.says.compact ? 44 : 48
            Rectangle {
                id: dot
                width: 28
                height: 28
                radius: 14
                anchors.verticalCenter: parent.verticalCenter
                color: step.row.now ? theme.primary : (step.row.done ? theme.elevation2 : "transparent")
                border.width: step.row.now || step.row.done ? 0 : 2
                border.color: theme.track
                FIcon {
                    anchors.centerIn: parent
                    visible: step.row.done
                    icon: "check"
                    iconSize: 16
                }
                GameText {
                    anchors.centerIn: parent
                    visible: !step.row.done
                    text: step.row.number
                    color: step.row.now ? theme.onPrimary : theme.textSecondary
                    bold: true
                    font.pixelSize: 14
                }
            }
            GameText {
                x: 42
                width: parent.width - x
                anchors.verticalCenter: parent.verticalCenter
                text: step.row.text
                color: step.row.now ? theme.textPrimary : theme.textSecondary
                bold: step.row.now
                font.pixelSize: side.says.storySize
            }
        }
    }
    Item { width: 1; height: side.says.compact ? 10 : 18; visible: side.says.running }
    GameText {
        objectName: "gameNote"
        visible: side.says.running
        width: side.width
        text: side.says.note
        font.pixelSize: side.says.textSize
    }
}
