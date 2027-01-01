import QtQuick
import "../../shell"

// The title, the line and the buttons. The workshop itself is drawn behind the header.
Item {
    objectName: "emptyWords"
    visible: host.emptyPage.shown

    Text {
        objectName: "emptyTitle"
        x: host.emptyPage.titleX
        y: host.emptyPage.titleY
        width: Math.max(1, host.emptyPage.titleW)
        text: host.emptyPage.title
        textFormat: Text.PlainText
        color: theme.textPrimary
        wrapMode: Text.NoWrap
        font.family: theme.fontFamily
        font.pixelSize: host.emptyPage.titleSize
        font.weight: 700
        lineHeight: host.emptyPage.titleStep
        lineHeightMode: Text.FixedHeight
    }

    Text {
        objectName: "emptyLine"
        x: host.emptyPage.lineX
        y: host.emptyPage.lineY
        width: Math.max(1, host.emptyPage.lineW)
        text: host.emptyPage.line
        textFormat: Text.PlainText
        color: theme.textPrimary
        wrapMode: Text.NoWrap
        font.family: theme.fontFamily
        font.pixelSize: host.emptyPage.lineSize
        font.weight: 500
        lineHeight: host.emptyPage.lineStep
        lineHeightMode: Text.FixedHeight
    }

    Repeater {
        model: host.emptyPage.buttons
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
            onClicked: host.emptyPage.press(label)
        }
    }
}
