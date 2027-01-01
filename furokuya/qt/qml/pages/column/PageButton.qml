import QtQuick
import QtQuick.Controls.Basic

// A button with the ring of the focus around it.
AbstractButton {
    id: control
    required property var view
    property string key: ""
    property string look: "plain"
    property string ground: ""
    property string ink: ""
    property int ringSpace: 5
    property int ringWidth: 3

    objectName: key
    hoverEnabled: true
    focusPolicy: Qt.NoFocus
    padding: 0
    font.family: theme.fontFamily
    font.weight: 700
    Accessible.name: text
    Accessible.role: Accessible.Button
    onClicked: view.press(key)

    background: Rectangle {
        radius: 4
        color: theme.buttonGround(control.look, control.pressed || control.hovered ? "hover" : "normal", control.ground, control.ink)
        border.width: theme.buttonBorderWidth(control.look, control.ground, control.ink)
        border.color: theme.buttonBorder(control.look, control.ground, control.ink)
    }

    contentItem: Item {
        PageText {
            anchors.centerIn: parent
            text: control.text
            color: theme.buttonInk(control.look, true, control.ground, control.ink)
            font: control.font
        }
    }

    Rectangle {
        enabled: false
        visible: control.view.focusKey === control.key
        anchors.fill: parent
        anchors.margins: -control.ringSpace
        radius: 8
        color: "transparent"
        border.width: control.ringWidth
        border.color: control.ground === "" ? theme.focus : theme.focusFor(control.ground)
    }
}
