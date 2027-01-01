import QtQuick
import QtQuick.Controls.Basic
import "../../controls"

// The page of a game: a picture, the strip, the lines below it, the story and the actions.
// It is made once and changes in place, so nothing goes away while it is looked at.
Rectangle {
    id: page
    objectName: "gamePage"
    readonly property var says: host.game.values

    visible: host.pages.gameOpen
    color: theme.canvas
    clip: true

    onWidthChanged: host.game.noteSize(width, height)
    onHeightChanged: host.game.noteSize(width, height)
    Component.onCompleted: host.game.noteSize(width, height)
    onVisibleChanged: if (visible) arrival.restart()

    Arrive {
        id: arrival
        target: page
    }

    // The library is below. Nothing goes through to it.
    MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        onPressed: function (mouse) { mouse.accepted = true }
    }

    // ---- the picture

    Rectangle {
        id: banner
        objectName: "gameBanner"
        width: parent.width
        height: page.says.banner
        color: theme.elevation2
        clip: true

        Image {
            id: picture
            objectName: "gamePicture"
            anchors.fill: parent
            source: page.says.url
            fillMode: Image.PreserveAspectCrop
            asynchronous: false
            cache: false
            opacity: page.says.url === "" ? 0 : 1
            Behavior on opacity {
                enabled: page.says.url !== ""
                NumberAnimation { duration: 140 }
            }
        }
        Image {
            objectName: "gameHer"
            anchors.bottom: parent.bottom
            x: parent.width - width - page.says.herRight
            width: page.says.herWidth
            height: page.says.herHeight
            source: page.says.herUrl
            visible: page.says.herUrl !== ""
            asynchronous: false
            cache: false
            opacity: visible ? 1 : 0
            Behavior on opacity {
                enabled: page.says.herUrl !== ""
                NumberAnimation { duration: 140 }
            }
        }
        Rectangle {
            anchors.fill: parent
            color: theme.canvas
            opacity: page.says.faded ? 0.62 : 0
            Behavior on opacity { NumberAnimation { duration: 120 } }
        }
    }

    AbstractButton {
        id: back
        objectName: "gameBack"
        x: 24
        y: 14
        width: 100
        height: theme.minTouch
        text: "Library"
        hoverEnabled: true
        focusPolicy: Qt.NoFocus
        Accessible.name: text
        onClicked: host.game.to_library()
        background: Rectangle { color: back.hovered || back.pressed ? theme.elevation2 : theme.canvas }
        contentItem: Item {
            Row {
                anchors.centerIn: parent
                spacing: 8
                FIcon { icon: "back"; iconSize: 18; anchors.verticalCenter: parent.verticalCenter }
                GameText {
                    text: back.text
                    bold: true
                    wrapMode: Text.NoWrap
                    font.pixelSize: 17
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }

    Row {
        anchors.right: parent.right
        anchors.rightMargin: 24
        y: 14
        spacing: 8
        opacity: page.says.faded ? 0.4 : 1
        Repeater {
            id: pictureButtons
            model: host.game.pictureModel
            delegate: GameButton {
                required property var model
                key: model.key
                row: model.row
            }
        }
    }

    Row {
        x: page.says.partsLeft
        y: page.says.partsTop
        spacing: 8
        opacity: page.says.faded ? 0.4 : 1
        Repeater {
            id: partButtons
            model: host.game.partsModel
            delegate: GameButton {
                required property var model
                key: model.key
                row: model.row
            }
        }
    }

    // ---- the strip and the lines

    GameStrip {
        id: strip
        y: banner.height
        width: parent.width
    }

    Column {
        id: lines
        objectName: "gameLines"
        y: strip.y + strip.height
        width: parent.width
        spacing: 1
        visible: !page.says.choosing && !page.says.advising
        opacity: page.says.faded ? 0.4 : 1
        Repeater {
            id: lineRows
            model: host.game.linesModel
            delegate: Rectangle {
                id: line
                required property var model
                readonly property var row: model.row
                property alias button: lineButton
                width: lines.width
                height: row.height
                color: theme.elevation1
                GameText {
                    x: page.says.margin
                    width: line.row.room
                    anchors.verticalCenter: parent.verticalCenter
                    text: line.row.line
                    font.pixelSize: page.says.textSize
                    lineHeight: 22
                    lineHeightMode: Text.FixedHeight
                }
                GameButton {
                    id: lineButton
                    visible: key !== ""
                    key: line.row.button.key ? line.row.button.key : ""
                    row: line.row.button
                    anchors.right: parent.right
                    anchors.rightMargin: page.says.margin
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }

    // ---- the story and the actions

    Flickable {
        id: list
        objectName: "gameScroll"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.top: lines.visible ? lines.bottom : strip.bottom
        visible: lines.visible
        opacity: page.says.faded ? 0.4 : 1
        contentWidth: width
        contentHeight: Math.max(
            story.y + story.height + 12,
            side.y + side.height + (page.says.running ? 0 : 8) + (page.says.compact ? 10 : 16))
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        clip: true
        onHeightChanged: page.tellSize()
        onContentHeightChanged: page.tellSize()

        GameStory {
            id: story
            scroller: list
            x: page.says.margin
            y: page.says.gap
            width: page.says.story
        }
        GameActions {
            id: side
            scroller: list
            x: page.says.actionsAt
            y: page.says.gap + 6
            width: page.says.actions
        }

        ScrollBar.vertical: ScrollBar {
            id: bar
            policy: ScrollBar.AsNeeded
            contentItem: Rectangle {
                implicitWidth: 8
                radius: 4
                visible: bar.size < 1
                color: bar.hovered || bar.pressed ? theme.textDisabled : theme.elevation3
            }
        }
    }

    GameCovers {
        id: choice
        anchors.fill: list
        visible: page.says.choosing
        onVisibleChanged: contentY = 0
    }

    GamePanel {
        id: panel
        anchors.fill: list
        visible: page.says.advising
        onVisibleChanged: page.tellSize()
        onHeightChanged: page.tellSize()
        onContentHeightChanged: page.tellSize()
    }

    function tellSize() {
        var view = panel.visible ? panel : list
        host.game.noteScroll(view.height, view.contentHeight)
    }

    // ---- moving

    Glide {
        id: glide
    }

    function shownList() {
        return page.says.choosing ? choice : page.says.advising ? panel : list
    }

    function buttons() {
        var all = [story.more], models = [strip.buttons, side.buttons, pictureButtons, partButtons]
        for (var m = 0; m < models.length; m++)
            for (var i = 0; i < models[m].count; i++)
                all.push(models[m].itemAt(i))
        for (var l = 0; l < lineRows.count; l++)
            if (lineRows.itemAt(l))
                all.push(lineRows.itemAt(l).button)
        return all.filter(function (button) { return button && button.visible && button.key !== "" })
    }

    function itemOf(name) {
        if (page.says.choosing)
            return choice.cardOf(name)
        if (page.says.advising)
            return panel.cardOf(name)
        return buttons().find(function (button) { return button.objectName === name && button.scroller }) || null
    }

    function inSight(view, item) {
        var top = item.mapToItem(view, 0, 0).y
        return top >= 0 && top + item.height <= view.height
    }

    function reveal(name) {
        var item = itemOf(name), view = shownList()
        if (!item || glide.most(view) <= 0)
            return
        var from = glide.place(view)
        var top = item.mapToItem(view.contentItem, 0, 0).y, room = 20
        if (top - room < from)
            glide.to(view, top - room)
        else if (top + item.height + room > from + view.height)
            glide.to(view, top + item.height + room - view.height)
    }

    property bool focusSeen: false

    Connections {
        target: host.game
        function onHoldPlaces() {
            var places = {}
            buttons().forEach(function (button) {
                var at = button.place()
                places[button.key] = { x: at.x, y: at.y }
            })
            var focused = itemOf(host.input.focusItem)
            page.focusSeen = focused !== null && inSight(shownList(), focused)
            host.game.notePlaces(places)
        }
        function onKeepInSight(name) {
            if (page.focusSeen)
                Qt.callLater(page.reveal, "game " + name)
        }
        function onScrollBy(delta) {
            glide.by(shownList(), delta)
        }
        function onScrollTo(y) {
            glide.stop()
            shownList().contentY = y
        }
    }

    Connections {
        target: host.input
        enabled: host.pages.gameOpen
        function onReveal(name) {
            page.reveal(name)
        }
    }

    Connections {
        target: host.pages
        function onFocusWhere(zone) {
            if (zone === "DETAIL")
                back.forceActiveFocus()
        }
    }
}
