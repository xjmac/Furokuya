import QtQuick
import QtQuick.Controls.Basic

// Where the game stands, and the button for what comes next. How far a patch is stands here as well.
Rectangle {
    id: strip
    objectName: "gameStrip"
    readonly property var says: host.game.values
    property alias buttons: steps

    height: Math.max(says.stripHeight, texts.implicitHeight + 12)
    color: says.ground

    GameText {
        id: word
        objectName: "gameWord"
        x: strip.says.margin
        anchors.verticalCenter: parent.verticalCenter
        text: strip.says.word
        color: strip.says.ink
        bold: true
        wrapMode: Text.NoWrap
        font.pixelSize: strip.says.wordSize
    }

    Column {
        id: texts
        x: word.x + word.implicitWidth + (strip.says.compact ? 22 : 32)
        width: Math.max((strip.says.running ? meter.x : row.x) - 24 - x, 180)
        anchors.verticalCenter: parent.verticalCenter
        Repeater {
            model: 2
            delegate: GameText {
                required property int index
                objectName: "gameLine" + (index + 1)
                width: texts.width
                visible: text !== ""
                text: strip.says.running ? (index ? strip.says.now : strip.says.step) : (index ? strip.says.line2 : strip.says.line1)
                color: strip.says.ink
                font.pixelSize: strip.says.textSize
                lineHeight: 24
                lineHeightMode: Text.FixedHeight
            }
        }
    }

    Row {
        id: row
        x: strip.width - strip.says.margin - width
        anchors.verticalCenter: parent.verticalCenter
        spacing: 14
        Repeater {
            id: steps
            model: host.game.stripModel
            delegate: GameButton {
                required property var model
                key: model.key
                row: model.row
                height: strip.says.compact ? 52 : 56
                ringAround: true
                ground: strip.says.ground
                ink: strip.says.ink
            }
        }
    }

    Item {
        id: meter
        visible: strip.says.running
        x: strip.width - strip.says.margin - width
        width: strip.says.meter
        height: 48
        anchors.verticalCenter: parent.verticalCenter

        GameText {
            objectName: "gameCount"
            text: strip.says.count
            color: strip.says.ink
            bold: true
            font.pixelSize: strip.says.textSize
        }
        GameText {
            anchors.right: parent.right
            text: strip.says.percent
            color: strip.says.ink
            bold: true
            font.pixelSize: strip.says.textSize
        }
        Rectangle {
            id: bar
            objectName: "gameBar"
            y: 26
            width: parent.width
            height: 18
            radius: 2
            color: theme.progressTrack
            border.width: 2
            border.color: strip.says.ink
            clip: true

            readonly property bool known: strip.says.share >= 0
            readonly property real inner: width - 4

            Rectangle {
                id: fill
                objectName: "gameBarFill"
                property real travel: 0
                x: 2 + (bar.known ? 0 : travel)
                y: 2
                height: parent.height - 4
                width: bar.known ? bar.inner * Math.min(1, strip.says.share) : bar.inner * 0.3
                color: strip.says.ink
                // The files are counted in jumps. The bar glides from one to the next.
                Behavior on width {
                    enabled: strip.says.running && host.pages.gameOpen
                    SmoothedAnimation { duration: 250; velocity: -1 }
                }
                SequentialAnimation on travel {
                    running: strip.says.running && host.pages.gameOpen && !bar.known
                    loops: Animation.Infinite
                    NumberAnimation { from: 0; to: bar.inner * 0.7; duration: 900; easing.type: Easing.InOutQuad }
                    NumberAnimation { from: bar.inner * 0.7; to: 0; duration: 900; easing.type: Easing.InOutQuad }
                }
            }
        }
    }
}
