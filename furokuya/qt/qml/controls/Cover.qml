import QtQuick

// The cover of a game, cut to this size.
//
// Only a file is loaded in Qt's own thread. An address that Python answers must never be: that thread asks Python
// while it holds a lock, and the window can wait for the same lock while it runs Python. Then both wait for good.
Item {
    id: cover
    property string address
    // In wide steps, so a window that is being resized does not make every picture again.
    readonly property real dots: width * host.shell.pixelRatio
    readonly property int steppedWidth: dots <= 60 ? 60 : Math.ceil(dots / 240) * 240

    onAddressChanged: show()
    Component.onCompleted: show()

    function show() {
        picture.asynchronous = address.startsWith("file:")
        picture.share = picture.asynchronous ? 1 : Qt.binding(() => host.shell.pixelRatio)
        picture.source = address
    }

    Image {
        id: picture
        anchors.fill: parent
        fillMode: Image.PreserveAspectCrop
        retainWhileLoading: true
        mipmap: true
        // Qt counts the scale of the desktop itself when it asks Python, and not when it reads a file.
        property real share: 1
        sourceSize.width: cover.steppedWidth / share
        sourceSize.height: cover.steppedWidth * 1.5 / share
        onStatusChanged: {
            if (status !== Image.Error || !source.toString().startsWith("file:"))
                return
            asynchronous = false
            share = Qt.binding(() => host.shell.pixelRatio)
            source = "image://covers/" + cover.address.split("&").pop()
        }
    }
}
