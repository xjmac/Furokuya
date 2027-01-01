import QtQuick
import QtQuick.Controls.Basic
import "../controls"
import "../shell"

// Dialogs are items in this window. Only the top one takes the keys.
// Without an item around them, so that they and the pages of PageLayer lie on each other in the order they came.
Repeater {
    model: host.dialogs.bandModel
    delegate: Item {
        id: band
        required property int index
        required property string title
        required property string body
        required property string strip
        required property string ink
        required property bool beside
        required property int margin
        required property int space
        required property int textWidth
        required property int viewHeight
        required property bool scrolls
        required property int buttonHeight
        required property int titleSize
        required property int bodySize
        required property int buttonSize
        required property int titlePad
        required property string qrSource
        required property real qrHeight
        required property string extra
        required property int extraHeight
        required property var toggle
        required property var buttons
        required property var hints
        required property bool isTop
        required property string backdrop
        required property int stack

        objectName: isTop ? "dialog" : ""
        anchors.fill: parent
        z: 40 + stack
        focus: isTop

        // Empty parts of the band still take the pointer, so a button under it does not.
        MouseArea {
            anchors.fill: parent
            z: -1
            onPressed: function (mouse) { mouse.accepted = true }
        }

        Rectangle {
            anchors.fill: parent
            color: theme.canvas
            visible: band.backdrop === ""
        }
        Image {
            anchors.fill: parent
            visible: band.backdrop !== ""
            source: band.backdrop
            fillMode: Image.Stretch
            cache: false
        }

        Item {
            id: stage
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            anchors.bottom: hintBar.top
            anchors.topMargin: 12
            anchors.bottomMargin: 12

            Item {
                id: plate
                width: parent.width
                height: card.height
                // In the middle of the window, and above the hints.
                y: Math.max(0, Math.min(stage.height - height, (band.height - height) / 2 - stage.y))

                Rectangle {
                    objectName: band.isTop ? "dialogCard" : ""
                    anchors.fill: parent
                    color: theme.elevation1
                }

                Column {
                    id: card
                    width: parent.width
                    spacing: 0

                Rectangle {
                    width: parent.width
                    height: titleText.implicitHeight + band.titlePad * 2
                    color: band.strip
                    Text {
                        id: titleText
                        objectName: band.isTop ? "dialogTitle" : ""
                        x: band.margin
                        y: band.titlePad
                        width: parent.width - 2 * band.margin
                        text: band.title
                        color: band.ink
                        wrapMode: Text.Wrap
                        font.family: theme.fontFamily
                        font.pixelSize: band.titleSize
                        font.weight: 700
                        textFormat: Text.PlainText
                    }
                }

                Item {
                    width: parent.width
                    // A short line must not pull the buttons up into the title strip.
                    // A full ``space`` under the row. The 5 px of the ring used to be counted inside the buttons.
                    height: Math.max(textBlock.y + textBlock.height, buttonRow.y + buttonRow.height) + band.space

                    Column {
                        id: textBlock
                        x: band.margin
                        y: band.beside ? band.space + Math.max(0, (buttonRow.height - height) / 2) : band.space
                        width: band.textWidth
                        spacing: 10

                        Flickable {
                            id: flick
                            objectName: band.isTop ? "dialogScroll" : ""
                            width: band.textWidth
                            height: Math.max(1, band.viewHeight)
                            contentWidth: width
                            contentHeight: Math.max(height, bodyText.implicitHeight)
                            clip: true
                            interactive: true
                            boundsBehavior: Flickable.StopAtBounds
                            flickableDirection: Flickable.VerticalFlick
                            visible: band.body !== ""

                            Text {
                                id: bodyText
                                objectName: band.isTop ? "dialogBody" : ""
                                width: band.textWidth
                                text: band.body
                                color: theme.textPrimary
                                wrapMode: Text.Wrap
                                font.family: theme.fontFamily
                                font.pixelSize: band.bodySize
                                font.weight: 500
                                textFormat: Text.PlainText
                                onImplicitHeightChanged: host.dialogs.noteContent(band.index, implicitHeight)
                                Component.onCompleted: host.dialogs.noteContent(band.index, implicitHeight)
                            }

                            onContentYChanged: host.dialogs.noteScroll(band.index, contentY)
                        }

                        Text {
                            objectName: band.isTop ? "dialogExtra" : ""
                            visible: band.extraHeight > 0
                            width: Math.min(440, band.textWidth)
                            height: band.extraHeight
                            text: band.extra
                            color: theme.textMuted
                            wrapMode: Text.Wrap
                            font.family: theme.fontFamily
                            font.pixelSize: 14
                            font.weight: 500
                            textFormat: Text.PlainText
                        }

                        Item {
                            id: toggle
                            visible: !!band.toggle
                            width: 340
                            height: 78

                            readonly property bool on: !!band.toggle && band.toggle.on

                            Rectangle {
                                objectName: band.isTop ? "dialogToggle" : ""
                                y: 9
                                width: 330
                                height: 64
                                radius: 4
                                color: theme.elevation2

                                Rectangle {
                                    anchors.fill: parent
                                    anchors.margins: -5
                                    radius: 8
                                    color: "transparent"
                                    border.width: band.toggle && band.toggle.focused ? 3 : 0
                                    border.color: theme.focus
                                }
                                Column {
                                    x: 20
                                    anchors.verticalCenter: parent.verticalCenter
                                    Text {
                                        height: 24
                                        verticalAlignment: Text.AlignVCenter
                                        text: band.toggle ? band.toggle.name : ""
                                        color: theme.textPrimary
                                        font.family: theme.fontFamily
                                        font.pixelSize: 16
                                        font.weight: 700
                                        textFormat: Text.PlainText
                                    }
                                    Text {
                                        height: 20
                                        verticalAlignment: Text.AlignVCenter
                                        text: band.toggle ? band.toggle.below : ""
                                        color: theme.textSecondary
                                        font.family: theme.fontFamily
                                        font.pixelSize: 14
                                        font.weight: 500
                                        textFormat: Text.PlainText
                                    }
                                }
                                Rectangle {
                                    x: parent.width - width - 12
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: 44
                                    height: 24
                                    radius: 12
                                    color: toggle.on ? theme.primary : theme.track
                                    Rectangle {
                                        width: 18
                                        height: 18
                                        radius: 9
                                        anchors.verticalCenter: parent.verticalCenter
                                        x: toggle.on ? parent.width - width - 3 : 3
                                        color: theme.textPrimary
                                        Behavior on x { NumberAnimation { duration: 100 } }
                                    }
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    onClicked: host.dialogs.pressToggle(band.index)
                                }
                            }
                        }

                        Image {
                            objectName: band.isTop ? "qrCode" : ""
                            visible: band.qrSource !== ""
                            source: band.qrSource
                            width: band.qrHeight
                            height: band.qrHeight
                            fillMode: Image.PreserveAspectFit
                            smooth: false
                            cache: false
                        }
                    }

                    Row {
                        id: buttonRow
                        // 5 px of ring room on each button, plus the 2 px the old row packed between them.
                        spacing: 12
                        x: parent.width - band.margin - width
                        // Stacked: 8 px under the text, then the 5 px the ring needs above the button.
                        y: band.beside ? band.space + Math.max(0, textBlock.height - height) : (textBlock.y + textBlock.height + 13)

                        Repeater {
                            model: band.buttons
                            delegate: AbstractButton {
                                id: choice
                                required property int index
                                required property string label
                                required property string kind
                                required property int buttonWidth
                                required property bool focused
                                objectName: band.isTop ? "dialogButton" + index : ""
                                text: label
                                width: buttonWidth
                                height: band.buttonHeight
                                hoverEnabled: true
                                focusPolicy: Qt.NoFocus
                                onClicked: host.dialogs.press(band.index, index)

                                readonly property string face: pressed ? "pressed" : (hovered ? "hover" : "normal")
                                readonly property color ground: theme.buttonGround(kind, face, theme.elevation1, theme.textPrimary)
                                readonly property color ink: theme.buttonInk(kind, true, theme.elevation1, theme.textPrimary)

                                background: Rectangle {
                                    radius: 4
                                    color: choice.ground
                                }
                                contentItem: Text {
                                    text: choice.label
                                    color: choice.ink
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    font.family: theme.fontFamily
                                    font.pixelSize: band.buttonSize
                                    font.weight: 700
                                    textFormat: Text.PlainText
                                }
                                Rectangle {
                                    // 5 px outside the button: a 3 px line and a 2 px gap, as the old frame draws it.
                                    anchors.fill: parent
                                    anchors.margins: -5
                                    radius: 8
                                    color: "transparent"
                                    border.width: choice.focused ? 3 : 0
                                    border.color: theme.focus
                                }
                            }
                        }
                    }
                }
            }
            }
        }

        Rectangle {
            id: hintBar
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 40
            color: theme.hintBar
            HintPills {
                anchors.left: parent.left
                anchors.leftMargin: host.shell.compact ? 24 : 32
                anchors.verticalCenter: parent.verticalCenter
                hintModel: band.hints
            }
        }

        Connections {
            target: host.dialogs
            function onScrollTo(row, y) {
                if (row === band.index)
                    flick.contentY = y
            }
        }

        Keys.onPressed: function (event) {
            if (!band.isTop)
                return
            if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                host.handleAction("SELECT")
            else if (event.key === Qt.Key_Escape)
                host.handleAction("BACK")
            else if (event.key === Qt.Key_Left)
                host.handleAction("LEFT")
            else if (event.key === Qt.Key_Right)
                host.handleAction("RIGHT")
            else if (event.key === Qt.Key_Up)
                host.handleAction("UP")
            else if (event.key === Qt.Key_Down)
                host.handleAction("DOWN")
            else if (event.key === Qt.Key_PageUp)
                host.handleAction("SCROLL_UP")
            else if (event.key === Qt.Key_PageDown)
                host.handleAction("SCROLL_DOWN")
            else if (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab)
                event.accepted = true
            else
                return
            event.accepted = true
        }

        onIsTopChanged: {
            if (isTop)
                forceActiveFocus()
        }
        Component.onCompleted: {
            if (isTop)
                forceActiveFocus()
        }
    }
}
