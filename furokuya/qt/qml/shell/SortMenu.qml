import QtQuick
import QtQuick.Controls.Basic

// The sort list lives in this window. A click outside it closes the list.
Item {
    id: layer
    property real menuX: 0
    property real menuY: 0
    anchors.fill: parent
    z: 30
    visible: host.shell.sortOpen

    MouseArea {
        anchors.fill: parent
        z: 0
        onClicked: host.shell.closeSort()
    }

    Rectangle {
        id: menu
        objectName: "sortMenu"
        z: 1
        width: host.shell.sortWidth
        height: list.implicitHeight
        radius: theme.radius
        color: theme.elevation2
        x: layer.menuX
        y: layer.menuY
        focus: true

        Column {
            id: list
            width: parent.width
            Repeater {
                model: host.shell.sorts
                delegate: AbstractButton {
                    id: choice
                    required property string label
                    required property bool chosen
                    required property int index
                    width: list.width
                    height: theme.minTouch
                    hoverEnabled: true
                    onClicked: host.shell.selectSort(label)
                    background: Rectangle {
                        color: choice.hovered ? theme.elevation3 : (choice.chosen ? theme.elevation3 : "transparent")
                    }
                    contentItem: Text {
                        leftPadding: 12
                        text: choice.label
                        color: theme.textPrimary
                        font.family: theme.fontFamily
                        font.pixelSize: host.shell.labelSize
                        font.weight: choice.chosen ? 700 : 500
                        verticalAlignment: Text.AlignVCenter
                        textFormat: Text.PlainText
                    }
                }
            }
        }

        Keys.onUpPressed: function (event) {
            host.shell.moveSort(-1)
            event.accepted = true
        }
        Keys.onDownPressed: function (event) {
            host.shell.moveSort(1)
            event.accepted = true
        }
        Keys.onReturnPressed: function (event) {
            host.shell.acceptSort()
            event.accepted = true
        }
        Keys.onEnterPressed: function (event) {
            host.shell.acceptSort()
            event.accepted = true
        }
        Keys.onEscapePressed: function (event) {
            host.shell.closeSort()
            event.accepted = true
        }
    }

    onVisibleChanged: {
        if (visible)
            menu.forceActiveFocus()
    }
}
