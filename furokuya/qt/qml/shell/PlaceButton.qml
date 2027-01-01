import QtQuick
import QtQuick.Controls.Basic
import "../controls"

// A button drawn on a picture: a solid one, a plain one, an underlined line, or Settings.
AbstractButton {
    id: control
    property string kind: "primary"
    property string iconName: ""
    property int labelSize: 16

    hoverEnabled: true
    focusPolicy: Qt.NoFocus
    padding: 0
    font.family: theme.fontFamily
    font.pixelSize: labelSize
    font.weight: 700
    Accessible.name: text !== "" ? text : iconName
    Accessible.role: Accessible.Button

    readonly property bool solid: kind === "primary" || kind === "plain"
    readonly property string styleName: kind === "primary" ? "primary" : "plain"
    readonly property string faceState: pressed ? "pressed" : (hovered ? "hover" : "normal")
    readonly property color groundColor: solid
        ? theme.buttonGround(styleName, faceState, "", "")
        : "transparent"
    readonly property color inkColor: kind === "primary"
        ? theme.buttonInk("primary", enabled, "", "")
        : theme.textPrimary
    readonly property bool ring: host.input.showsRing && host.input.focusItem === objectName

    background: Rectangle {
        radius: control.solid ? 6 : 0
        color: control.groundColor

        Rectangle {
            visible: control.kind === "link"
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 8
            width: Math.min(parent.width, label.implicitWidth)
            height: 2
            color: theme.primary
        }

        Rectangle {
            visible: control.kind === "settings" && control.hovered
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: theme.textPrimary
        }
    }

    contentItem: Item {
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 8
            FIcon {
                visible: control.iconName !== ""
                icon: control.iconName
                iconSize: 20
                ink: control.inkColor
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                id: label
                visible: control.text !== ""
                text: control.text
                textFormat: Text.PlainText
                color: control.inkColor
                font: control.font
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }

    Rectangle {
        z: 2
        enabled: false
        anchors.fill: parent
        anchors.margins: -theme.focusWidth
        radius: (control.solid ? 6 : theme.radius) + theme.focusWidth
        color: "transparent"
        border.width: control.ring ? theme.focusWidth : 0
        border.color: theme.focus
    }
}
