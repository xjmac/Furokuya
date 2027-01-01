import QtQuick

// The cover of a game, cut to this size.
//
// Only a file is loaded in Qt's own thread. An address that Python answers must never be: that thread asks Python
// while it holds a lock, and the window can wait for the same lock while it runs Python. Then both wait for good.
Item {
    id: cover
    property string address
    // In wide steps, so a window that is being resized does not make every picture again.
    readonly property int steppedWidth: width <= 60 ? 60 : Math.ceil(width / 240) * 240

    onAddressChanged: show()
    Component.onCompleted: show()

    function show() {
        picture.asynchronous = address.startsWith("file:")
        picture.source = address
    }

    Image {
        id: picture
        anchors.fill: parent
        fillMode: Image.PreserveAspectCrop
        retainWhileLoading: true
        mipmap: true
        sourceSize.width: cover.steppedWidth
        sourceSize.height: cover.steppedWidth * 1.5
        onStatusChanged: {
            if (status !== Image.Error || !source.toString().startsWith("file:"))
                return
            asynchronous = false
            source = "image://covers/" + cover.address.split("&").pop()
        }
    }
}
