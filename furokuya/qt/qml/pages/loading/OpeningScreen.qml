import QtQuick

// Furoko opens the workshop. The picture stays full size while the cover rolls up from the bottom.
Item {
    id: shade
    objectName: "openingScreen"
    x: 0
    y: 0
    width: parent ? parent.width : 0
    height: parent ? Math.max(0, parent.height * host.opening.cover) : 0
    visible: host.opening.shown
    clip: true
    z: 200

    readonly property int barH: Math.max(Math.round((parent ? parent.height : 0) / 160), 3)

    FrameAnimation {
        running: host.opening.rolling
        onTriggered: host.opening.tick()
    }

    Rectangle {
        anchors.fill: parent
        color: theme.canvas
    }

    Image {
        objectName: "openingPicture"
        width: shade.parent ? shade.parent.width : 0
        height: shade.parent ? shade.parent.height : 0
        visible: host.opening.url !== ""
        source: host.opening.url
        fillMode: Image.Pad
        verticalAlignment: Image.AlignTop
        horizontalAlignment: Image.AlignLeft
        asynchronous: false
        cache: false
        smooth: false
    }

    Rectangle {
        objectName: "openingTrack"
        y: (shade.parent ? shade.parent.height : 0) - shade.barH
        width: shade.parent ? shade.parent.width : 0
        height: shade.barH
        color: theme.elevation3
    }

    Rectangle {
        objectName: "openingBar"
        y: (shade.parent ? shade.parent.height : 0) - shade.barH
        width: Math.round((shade.parent ? shade.parent.width : 0) * host.opening.done)
        height: shade.barH
        color: theme.primary
    }

    MouseArea {
        anchors.fill: parent
        onPressed: host.opening.close()
    }
}
