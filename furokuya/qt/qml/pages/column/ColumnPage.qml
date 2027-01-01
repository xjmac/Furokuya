import QtQuick
import QtQuick.Controls.Basic
import "../../controls"
import "../../shell"

// A strip at the top, a column on the left, beside it what is chosen there, and the lake at night behind it.
Rectangle {
    id: page
    required property var view
    readonly property var says: view.values

    color: theme.canvas
    Component.onCompleted: {
        forceActiveFocus() // the search below gives the cursor away
        arrival.start()
    }

    Arrive {
        id: arrival
        target: page
    }

    // Nothing goes through to what is below.
    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        onPressed: function (mouse) { mouse.accepted = true }
    }

    Image {
        objectName: "pageLake"
        width: parent.width
        height: host.shell.height // also when lines below the page make it lower
        source: host.lake
        fillMode: Image.PreserveAspectCrop
        asynchronous: true
        opacity: status === Image.Ready ? 1 : 0
    }

    PageStrip {
        id: strip
        view: page.view
        width: parent.width
    }

    // ---- the column

    Flickable {
        id: column
        objectName: "pageColumn"
        x: page.says.columnX
        y: strip.height + page.says.top
        width: page.says.columnWidth
        height: page.says.columnHeight
        visible: width > 0
        contentWidth: width
        contentHeight: page.says.columnContent
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        clip: true

        Repeater {
            model: page.view.columnModel
            delegate: PagePart {
                required property var model
                view: page.view
                row: model.row
            }
        }

        HoverHandler {
            onHoveredChanged: page.view.noteOverColumn(hovered)
        }
        ScrollBar.vertical: PageBar {}
    }

    // A large picture in place of the column. The one before stays until the next is drawn.
    Rectangle {
        objectName: "pageCover"
        visible: width > 0
        x: page.says.columnX + 5
        y: strip.height + page.says.top + 5
        width: page.says.coverWidth ? page.says.coverWidth : 0
        height: page.says.coverHeight ? page.says.coverHeight : 0
        color: theme.elevation1
        Image {
            objectName: "pageCoverPicture"
            anchors.fill: parent
            source: page.says.cover ? page.says.cover : ""
            cache: false
        }
    }

    // What stands still above the list.
    Repeater {
        model: page.view.aboveModel
        delegate: PagePart {
            required property var model
            view: page.view
            row: model.row
            transform: Translate {
                x: page.says.sideX
                y: strip.height + page.says.top
            }
        }
    }

    // ---- the line above the list

    Item {
        id: head
        x: page.says.sideX + 5
        y: strip.height + page.says.top + 5
        width: page.says.listWidth - 10
        height: page.says.headHeight

        HeadButton {
            id: back
            objectName: "pageUp"
            visible: page.says.headBack
            iconName: "back"
            width: theme.minTouch
            onClicked: page.view.pressHead("back")
            Accessible.name: "Back"
        }
        PageText {
            id: light
            objectName: "pageWay"
            x: back.visible ? back.width + 6 : 0
            height: parent.height
            verticalAlignment: Text.AlignVCenter
            text: page.says.headLight
            color: theme.textSecondary
            font.pixelSize: page.says.headSize
        }
        PageText {
            objectName: "pageHeading"
            x: light.x + light.implicitWidth
            height: parent.height
            verticalAlignment: Text.AlignVCenter
            text: page.says.heading
            bold: true
            font.pixelSize: page.says.headSize
        }
        HeadButton {
            objectName: "pageHeadButton"
            visible: page.says.headButton !== ""
            anchors.right: parent.right
            width: page.says.headButtonWidth
            iconName: page.says.headIcon
            text: page.says.headButton
            font.pixelSize: page.says.headButtonSize
            onClicked: page.view.pressHead("button")
        }
    }

    // ---- the list

    Rectangle {
        anchors.fill: list
        anchors.leftMargin: 5 // where the rows begin
        visible: !!page.says.listGround
        color: theme.canvas
    }

    Flickable {
        id: list
        objectName: "pageList"
        x: page.says.sideX
        y: strip.height + page.says.top + page.says.listTop
        width: page.says.sideWidth
        height: page.says.viewHeight
        contentWidth: width
        contentHeight: Math.max(page.says.contentHeight, 1)
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        clip: true
        onContentYChanged: page.view.noteScroll(contentY)

        Repeater {
            model: page.view.itemModel
            delegate: PagePart {
                required property var model
                view: page.view
                row: model.row
            }
        }
        ScrollBar.vertical: PageBar {}
    }

    // ---- the bar

    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 40
        visible: page.says.hintBar
        color: theme.hintBar
        HintPills {
            objectName: "pageHints"
            x: page.says.compact ? 24 : 32
            anchors.verticalCenter: parent.verticalCenter
            hintModel: page.view.hints
        }
        PageText {
            objectName: "pageNote"
            anchors.right: parent.right
            anchors.rightMargin: page.says.margin
            anchors.verticalCenter: parent.verticalCenter
            text: page.says.note
            color: theme.textSecondary
            font.pixelSize: 14
        }
    }

    // ---- moving

    Glide { id: glide }
    Glide { id: columnGlide }

    function show(mover, view, top, high, room) {
        if (mover.most(view) <= 0)
            return
        var from = mover.place(view)
        if (top - room < from)
            mover.to(view, top - room)
        else if (top + high + room > from + view.height)
            mover.to(view, top + high + room - view.height)
    }

    Connections {
        target: page.view
        function onReveal(y, height) {
            page.show(glide, list, y, height, 20)
        }
        function onJumpTo(y) {
            glide.stop()
            list.cancelFlick()
            list.contentY = y
        }
        function onScrollBy(distance) {
            glide.by(list, distance)
        }
        function onColumnTo(y) {
            page.show(columnGlide, column, y, 60, 0)
        }
        function onColumnBy(distance) {
            columnGlide.by(column, distance)
        }
        function onTypingChanged() {
            if (page.view.typingKey === "")
                page.forceActiveFocus()
        }
    }

    component PageBar: ScrollBar {
        id: bar
        policy: ScrollBar.AsNeeded
        contentItem: Rectangle {
            implicitWidth: 8
            radius: 4
            visible: bar.size < 1
            color: bar.hovered || bar.pressed ? theme.textDisabled : theme.elevation3
        }
    }

    // No block behind it. A thin line shows where the pointer is.
    component HeadButton: AbstractButton {
        id: button
        property string iconName: ""
        height: theme.minTouch
        hoverEnabled: true
        focusPolicy: Qt.NoFocus
        padding: 0
        font.family: theme.fontFamily
        font.weight: 700
        Accessible.role: Accessible.Button
        background: Item {
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: theme.textPrimary
                visible: button.hovered || button.pressed
            }
        }
        contentItem: Item {
            Row {
                anchors.centerIn: parent
                spacing: 8
                FIcon {
                    icon: button.iconName
                    iconSize: 24
                    anchors.verticalCenter: parent.verticalCenter
                }
                PageText {
                    visible: text !== ""
                    text: button.text
                    font: button.font
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }
}
