import QtQuick

// How it stands. What is around it takes the press.
Rectangle {
    id: track
    property bool on: false
    property int inset: 3

    width: 44
    height: 24
    radius: 12
    color: on ? theme.primary : theme.track
    Behavior on color { ColorAnimation { duration: 100 } }

    Rectangle {
        width: track.height - 2 * track.inset
        height: width
        radius: width / 2
        y: track.inset
        x: track.on ? track.width - width - track.inset : track.inset
        color: theme.textPrimary
        Behavior on x { NumberAnimation { duration: 100; easing.type: Easing.OutQuad } }
    }
}
