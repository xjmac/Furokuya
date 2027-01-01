import QtQuick
import QtQuick.Controls.Basic
import "../controls"

// No block behind the icon. A chosen chip has a pink line; a hover has a thin light one.
AbstractButton {
    id: control
    property string iconName: ""
    property bool chosen: false
    property int labelSize: theme.fontButton

    hoverEnabled: true
    focusPolicy: Qt.NoFocus
    implicitHeight: theme.minTouch
    implicitWidth: Math.max(theme.minTouch, content.implicitWidth + 8)
    font.family: theme.fontFamily
    font.pixelSize: labelSize
    font.weight: 700
    padding: 0
    Accessible.name: text !== "" ? text : iconName
    Accessible.role: Accessible.Button

    background: Item {
        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: control.chosen ? 3 : (control.hovered && control.enabled ? 1 : 0)
            color: control.chosen ? theme.primary : theme.textPrimary
            visible: height > 0
        }
    }

    contentItem: Item {
        id: content
        implicitWidth: row.implicitWidth
        implicitHeight: theme.minTouch
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 8
            FIcon {
                visible: control.iconName !== ""
                icon: control.iconName
                iconSize: 20
                ink: control.enabled ? theme.textPrimary : theme.textDisabled
                anchors.verticalCenter: parent.verticalCenter
            }
            Text {
                visible: control.text !== ""
                text: control.text
                color: control.enabled ? theme.textPrimary : theme.textDisabled
                font: control.font
                textFormat: Text.PlainText
                anchors.verticalCenter: parent.verticalCenter
            }
        }
    }

    Rectangle {
        z: 2
        enabled: false
        anchors.fill: parent
        anchors.margins: -theme.focusWidth
        radius: theme.radius + theme.focusWidth
        color: "transparent"
        border.width: host.input.showsRing && host.input.focusItem === control.objectName ? theme.focusWidth : 0
        border.color: theme.focus
    }
}
