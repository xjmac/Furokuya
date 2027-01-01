import QtQuick
import "../../shell"

// The page until a patch folder is chosen. The words are part of the picture.
Item {
    objectName: "firstRunPage"
    visible: host.firstRun.shown

    Rectangle {
        anchors.fill: parent
        color: theme.hintBar
    }

    Image {
        objectName: "firstRunPicture"
        anchors.fill: parent
        visible: host.firstRun.url !== ""
        source: host.firstRun.url !== "" ? host.firstRun.url : ""
        fillMode: Image.Pad
        verticalAlignment: Image.AlignTop
        horizontalAlignment: Image.AlignLeft
        asynchronous: false
        cache: false
        smooth: false
    }

    Repeater {
        model: host.firstRun.buttons
        delegate: PlaceButton {
            required property string itemName
            required property string label
            required property string face
            required property string glyph
            required property int placeX
            required property int placeY
            required property int wide
            required property int high
            required property int fontSize
            objectName: itemName
            x: placeX
            y: placeY
            width: Math.max(wide, theme.minTouch)
            height: Math.max(high, theme.minTouch)
            text: label
            kind: face
            iconName: glyph
            labelSize: fontSize
            onClicked: host.firstRun.press(itemName)
        }
    }
}
