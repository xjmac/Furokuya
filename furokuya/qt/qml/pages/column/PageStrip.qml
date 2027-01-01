import QtQuick

// What the page is for, and the buttons that leave it.
Rectangle {
    id: strip
    objectName: "pageStrip"
    required property var view
    readonly property var says: view.values

    height: says.stripHeight
    color: says.stripGround

    PageText {
        id: word
        objectName: "pageWord"
        x: strip.says.margin
        anchors.verticalCenter: parent.verticalCenter
        text: strip.says.word
        color: strip.says.stripInk
        bold: true
        font.pixelSize: strip.says.wordSize
    }

    PageText {
        objectName: "pageLines"
        x: word.x + word.implicitWidth + strip.says.wordGap
        anchors.verticalCenter: parent.verticalCenter
        text: strip.says.stripLines
        color: strip.says.stripInk
        font.pixelSize: strip.says.lineSize
        lineHeight: 22
        lineHeightMode: Text.FixedHeight
    }

    Row {
        x: strip.width - strip.says.margin - width
        anchors.verticalCenter: parent.verticalCenter
        spacing: 14
        Repeater {
            model: strip.says.stripButtons
            delegate: PageButton {
                required property var modelData
                view: strip.view
                key: modelData.key
                look: modelData.look
                text: modelData.text
                width: modelData.width
                height: strip.says.stripButtonHeight
                font.pixelSize: strip.says.stripButtonSize
                ground: strip.says.stripGround
                ink: strip.says.stripInk
                ringSpace: 7
                ringWidth: 4
            }
        }
    }
}
