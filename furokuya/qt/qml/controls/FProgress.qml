import QtQuick

// The footer bar is 4 px: pink on the hint-bar colour. ``busy`` slides a piece of it.
Item {
    id: root
    property real value: 0
    property bool busy: false
    property bool barEnabled: true

    implicitHeight: 4
    implicitWidth: 200

    Rectangle {
        objectName: root.objectName + "Track"
        anchors.fill: parent
        color: theme.hintBar
    }

    Rectangle {
        id: fill
        objectName: root.objectName + "Fill"
        height: parent.height
        width: root.busy ? Math.max(24, parent.width * 0.35) : parent.width * Math.max(0, Math.min(1, root.value))
        color: root.barEnabled ? theme.primary : theme.textDisabled
        x: root.busy ? travel : 0
        property real travel: 0
        NumberAnimation on travel {
            running: root.busy && root.width > fill.width
            from: 0
            to: Math.max(0, root.width - fill.width)
            duration: 900
            loops: Animation.Infinite
        }
    }
}
