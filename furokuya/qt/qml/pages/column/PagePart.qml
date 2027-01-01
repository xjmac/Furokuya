import QtQuick
import QtQuick.Controls.Basic
import "../../controls"

// One part of the page. ``row`` says what it is and what is on it.
Item {
    id: part
    required property var view
    required property var row
    property bool lake: true // behind the page

    x: row.x
    y: row.y
    width: row.width
    height: row.height

    Loader {
        anchors.fill: parent
        sourceComponent: ({
            row: lineComponent, toggle: lineComponent, text: textComponent, button: buttonComponent, field: fieldComponent,
            "switch": switchComponent, picture: pictureComponent, icon: iconComponent,
            box: boxComponent, marked: markedComponent, dot: dotComponent
        })[part.row.kind]
    }

    // The lake shows through what has the colour of the page, and a little through a panel.
    function overLake(color) {
        if (!lake)
            return color
        if (color === theme.canvas)
            return "transparent"
        return color === theme.elevation1 ? Qt.alpha(color, 0.66) : color
    }

    component Ring: Rectangle {
        property bool on: false
        enabled: false
        visible: on
        color: "transparent"
        radius: 8
        border.width: 3
        border.color: theme.focus
    }

    // All of a picture, as large as its place allows, but never larger than it is.
    component WholeImage: Image {
        anchors.centerIn: parent
        readonly property real share: Math.min(
            1 / Screen.devicePixelRatio, parent.width / Math.max(implicitWidth, 1), parent.height / Math.max(implicitHeight, 1))
        width: Math.max(1, Math.round(implicitWidth * share))
        height: Math.max(1, Math.round(implicitHeight * share))
        cache: false
    }

    Component {
        id: textComponent
        PageText {
            objectName: part.row.key
            text: part.row.text
            color: part.row.color
            bold: part.row.bold
            font.pixelSize: part.row.size
            lineHeight: part.row.line
            lineHeightMode: Text.FixedHeight
        }
    }

    Component {
        id: iconComponent
        FIcon {
            objectName: part.row.key
            icon: part.row.icon
            iconSize: part.row.size
            ink: part.row.ink ? part.row.ink : theme.textPrimary
        }
    }

    Component {
        id: boxComponent
        Rectangle {
            objectName: part.row.key
            radius: part.row.radius
            color: part.overLake(part.row.color)
        }
    }

    // A text on a dark ground with some of it in pink. Python has broken it into these pieces.
    Component {
        id: markedComponent
        Rectangle {
            objectName: part.row.key
            radius: 4
            color: theme.hintBar
            Repeater {
                model: part.row.pieces
                delegate: Rectangle {
                    id: piece
                    required property var modelData
                    x: modelData.x
                    y: modelData.y
                    width: modelData.width
                    height: modelData.height
                    color: modelData.pink ? theme.primary : "transparent"
                    PageText {
                        y: piece.modelData.above
                        text: piece.modelData.text
                        color: piece.modelData.pink ? theme.onPrimary : theme.textPrimary
                        font.pixelSize: part.row.size
                    }
                }
            }
        }
    }

    // What stands before a step: its number while it is done now or still to come, and later a sign.
    Component {
        id: dotComponent
        Rectangle {
            readonly property bool now: part.row.state === "now"
            readonly property bool ahead: part.row.state === "ahead"
            objectName: part.row.key
            radius: width / 2
            color: now ? theme.primary : ahead ? "transparent" : theme.elevation2
            border.width: ahead ? 2 : 0
            border.color: theme.track
            FIcon {
                anchors.centerIn: parent
                visible: part.row.icon !== ""
                icon: part.row.icon
                iconSize: 16
            }
            PageText {
                anchors.centerIn: parent
                text: part.row.text
                color: parent.now ? theme.onPrimary : theme.textSecondary
                bold: true
                font.pixelSize: 14
            }
        }
    }

    Component {
        id: buttonComponent
        Item {
            PageButton {
                anchors.fill: parent
                anchors.margins: 5
                view: part.view
                key: part.row.key
                look: part.row.look
                text: part.row.text
                font.pixelSize: part.row.size
            }
        }
    }

    Component {
        id: fieldComponent
        PageField {
            view: part.view
            row: part.row
        }
    }

    Component {
        id: switchComponent
        AbstractButton {
            objectName: part.row.key
            focusPolicy: Qt.NoFocus
            padding: 0
            Accessible.name: part.row.name
            Accessible.role: Accessible.CheckBox
            onClicked: part.view.press(part.row.key)
            contentItem: Item {
                PageSwitch {
                    id: knob
                    x: 5
                    anchors.verticalCenter: parent.verticalCenter
                    on: part.row.on
                    Rectangle {
                        visible: part.view.focusKey === part.row.key
                        anchors.fill: parent
                        anchors.margins: -4
                        radius: 16
                        color: "transparent"
                        border.width: 2
                        border.color: theme.focus
                    }
                }
                PageText {
                    x: knob.x + knob.width + 11
                    anchors.verticalCenter: parent.verticalCenter
                    text: part.row.name
                    bold: true
                    font.pixelSize: part.row.size
                }
            }
        }
    }

    // An icon, a name with a line above or below it, and at the end a note, a box or a switch.
    Component {
        id: lineComponent
        Item {
            id: line
            readonly property var row: part.row
            readonly property bool toggles: row.kind === "toggle"

            AbstractButton {
                id: press
                objectName: line.row.key
                anchors.fill: parent
                anchors.margins: 5
                hoverEnabled: true
                focusPolicy: Qt.NoFocus
                padding: 0
                Accessible.name: line.row.name
                Accessible.role: line.toggles ? Accessible.CheckBox : Accessible.Button
                onClicked: part.view.press(line.row.key)

                background: Rectangle {
                    radius: 4
                    color: part.overLake(press.hovered || press.pressed ? line.row.hover : line.row.ground)
                }

                contentItem: Item {
                    Item {
                        id: sign
                        x: 20
                        width: line.row.icon === "" ? 0 : (line.row.place ? line.row.place : line.row.iconSize)
                        height: parent.height
                        FIcon {
                            anchors.centerIn: parent
                            visible: line.row.icon !== "" && !line.row.picture
                            icon: line.row.icon
                            iconSize: line.row.iconSize
                            ink: line.row.ink
                        }
                        Image {
                            anchors.centerIn: parent
                            visible: !!line.row.picture
                            width: line.row.pictureWidth ? line.row.pictureWidth : 0
                            height: line.row.pictureHeight ? line.row.pictureHeight : 0
                            source: line.row.picture ? line.row.picture : ""
                            cache: false
                            opacity: status === Image.Ready ? 1 : 0
                            Behavior on opacity { NumberAnimation { duration: 120 } }
                        }
                    }
                    Column {
                        x: sign.width ? sign.x + sign.width + 16 : 20
                        anchors.verticalCenter: parent.verticalCenter
                        PageText {
                            visible: text !== ""
                            height: 18
                            verticalAlignment: Text.AlignVCenter
                            text: line.row.above ? line.row.above : ""
                            color: line.row.soft
                            font.pixelSize: line.row.small
                        }
                        PageText {
                            height: line.row.size + 8
                            verticalAlignment: Text.AlignVCenter
                            text: line.row.name
                            color: line.row.ink
                            bold: line.toggles || line.row.bold
                            font.pixelSize: line.row.size
                        }
                        PageText {
                            visible: text !== ""
                            height: 20
                            verticalAlignment: Text.AlignVCenter
                            text: line.row.below
                            color: line.row.soft
                            font.pixelSize: line.row.small
                        }
                    }
                    PageText {
                        visible: !line.toggles && text !== ""
                        anchors.right: parent.right
                        anchors.rightMargin: line.row.boxed ? 70 : 20
                        anchors.verticalCenter: parent.verticalCenter
                        text: line.row.end ? line.row.end : ""
                        color: line.row.does ? line.row.ink : line.row.soft
                        bold: !!line.row.does
                        font.underline: !!line.row.does
                        font.pixelSize: line.row.endSize ? line.row.endSize : 14
                    }
                    Rectangle {
                        visible: !!line.row.boxed
                        anchors.right: parent.right
                        anchors.rightMargin: 20
                        anchors.verticalCenter: parent.verticalCenter
                        width: 30
                        height: 30
                        radius: 4
                        color: line.row.ticked ? theme.selected : "transparent"
                        border.width: 2
                        border.color: line.row.soft
                        FIcon {
                            anchors.centerIn: parent
                            visible: !!line.row.ticked
                            icon: "check"
                            iconSize: 22
                            ink: theme.onSelected
                        }
                    }
                    PageSwitch {
                        visible: line.toggles
                        anchors.right: parent.right
                        anchors.rightMargin: 20
                        anchors.verticalCenter: parent.verticalCenter
                        inset: 0
                        on: !!line.row.on
                    }
                }
            }
            Ring { anchors.fill: parent; on: part.view.focusKey === part.row.key }
        }
    }

    // A picture with the name of its file. It may be loaded later than the rest.
    Component {
        id: pictureComponent
        AbstractButton {
            id: card
            objectName: part.row.key
            focusPolicy: Qt.NoFocus
            padding: 0
            Accessible.name: part.row.name
            Accessible.role: Accessible.Button
            onClicked: part.view.press(part.row.key)
            contentItem: Item {
                Rectangle {
                    x: 5
                    y: 5
                    width: part.row.wide
                    height: part.row.high
                    color: theme.elevation1
                    WholeImage {
                        objectName: part.row.key + "Picture"
                        visible: !moving.visible || moving.status !== Image.Ready
                        source: part.row.url
                        opacity: status === Image.Ready ? 1 : 0
                        Behavior on opacity { NumberAnimation { duration: 120 } }
                    }
                    WholeImage {
                        id: moving
                        objectName: part.row.key + "Moving"
                        visible: part.view.movingKey === part.row.key
                        source: visible ? part.view.movingUrl : ""
                    }
                    PageText {
                        anchors.centerIn: parent
                        visible: part.row.missing
                        text: "No picture"
                        color: theme.textSecondary
                        font.pixelSize: 14
                    }
                    Rectangle {
                        visible: part.row.mark !== ""
                        anchors.bottom: parent.bottom
                        width: parent.width
                        height: 28
                        color: theme.selected
                        Row {
                            anchors.centerIn: parent
                            spacing: 6
                            FIcon { icon: "check"; iconSize: 18; ink: theme.onSelected }
                            PageText { text: part.row.mark; color: theme.onSelected; bold: true; font.pixelSize: 14 }
                        }
                    }
                }
                PageText {
                    x: 5
                    y: part.row.high + 10
                    height: 20
                    verticalAlignment: Text.AlignVCenter
                    text: part.row.name
                    font.pixelSize: 14
                }
            }
            Ring {
                on: part.view.focusKey === part.row.key
                width: part.row.wide + 10
                height: part.row.high + 10
            }
        }
    }
}
