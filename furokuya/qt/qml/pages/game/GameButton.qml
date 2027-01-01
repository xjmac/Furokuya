import QtQuick
import QtQuick.Controls.Basic
import "../../controls"

// Every button on the page of a game. What it says and does comes from ``row``.
AbstractButton {
    id: control
    property string key: ""
    property var row: ({})
    property var scroller: null // the list it moves with
    property bool ringAround: false // on the strip the ring goes around the button, elsewhere it is inside the edge
    property bool startsLeft: false // the text starts at the left end
    property string ground: "" // behind a button that is only a line
    property string ink: ""

    readonly property string look: row.look ? row.look : "plain"
    readonly property bool can: row.enabled !== false
    readonly property string face: can && (pressed || hovered) ? "hover" : "normal"
    readonly property bool bare: look === "canvas"
    readonly property color faceColor: bare ? (face === "hover" ? theme.elevation2 : theme.canvas) : theme.buttonGround(look, face, ground, ink)
    readonly property color restColor: bare ? theme.canvas : theme.buttonGround(look, "normal", ground, ink)
    readonly property color inkColor: bare ? theme.textPrimary : theme.buttonInk(look, can, ground, ink)
    readonly property bool ringed: host.input.showsRing && host.input.focusItem === objectName

    objectName: key !== "" ? "game " + key : ""
    text: row.text ? row.text : ""
    implicitWidth: row.width ? row.width : 0
    implicitHeight: theme.minTouch
    hoverEnabled: true
    focusPolicy: Qt.NoFocus
    padding: 0
    font.family: theme.fontFamily
    font.pixelSize: row.size ? row.size : 15
    font.weight: 700
    Accessible.name: text
    Accessible.role: Accessible.Button

    // Where it is on the page, wherever the list has been scrolled to.
    function place() {
        var point = control.mapToItem(null, 0, 0)
        return Qt.point(point.x, point.y + (scroller ? scroller.contentY : 0))
    }

    onClicked: {
        var at = place()
        host.game.clicked(key, at.x, at.y)
    }

    background: Rectangle {
        radius: control.bare || (control.look === "selected" && !control.ringAround) ? 0 : 4
        color: control.faceColor
        border.width: control.bare ? 0 : theme.buttonBorderWidth(control.look, control.ground, control.ink)
        border.color: control.bare ? "transparent" : theme.buttonBorder(control.look, control.ground, control.ink)
    }

    contentItem: Item {
        Text {
            id: label
            readonly property int room: control.width - 2 * (control.startsLeft ? 14 : 0) - (sign.visible ? 30 : 0) - (note.visible ? note.implicitWidth + 8 : 0)
            x: control.startsLeft ? 14 : Math.round((parent.width - width - (sign.visible ? 26 : 0)) / 2)
            anchors.verticalCenter: parent.verticalCenter
            width: Math.min(implicitWidth, Math.max(room, 0))
            text: control.text
            color: control.inkColor
            font: control.font
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        FIcon {
            id: sign
            visible: !!control.row.icon
            icon: control.row.icon ? control.row.icon : ""
            iconSize: 18
            ink: control.row.iconInk ? control.row.iconInk : theme.textPrimary
            x: label.x + label.width + 8
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            id: note
            visible: text !== ""
            text: control.row.note ? control.row.note : ""
            anchors.right: parent.right
            anchors.rightMargin: 14
            anchors.verticalCenter: parent.verticalCenter
            color: theme.primary
            font.family: theme.fontFamily
            font.pixelSize: 13
            font.weight: 500
            textFormat: Text.PlainText
        }
    }

    Rectangle {
        z: 2
        enabled: false
        visible: control.ringed
        anchors.fill: parent
        anchors.margins: control.ringAround ? -7 : 0
        radius: control.ringAround ? 8 : 4
        color: "transparent"
        border.width: control.ringAround ? 4 : 3
        border.color: theme.focusFor(control.ringAround ? control.ground : String(control.restColor))
    }
}
