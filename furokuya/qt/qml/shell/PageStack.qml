import QtQuick
import QtQuick.Controls.Basic
import "../controls"
import "../pages/first_run"
import "../pages/empty"

// The library stays underneath. A game and Settings are drawn over it, outside this item.
Item {
    id: stack

    readonly property bool gamesShown: !host.firstRun.shown && !host.emptyPage.shown

    function libraryView() {
        return host.shell.viewName === "List" ? nameList : posterGrid
    }

    function revealCard(name) {
        if (!name || name.indexOf("card") !== 0)
            return
        var view = libraryView()
        var index = host.library.indexOf(name.substring(4))
        if (index < 0)
            return
        var columns = Math.max(1, host.library.columns)
        var row = Math.floor(index / columns)
        var cell = host.library.cellHeight
        var cellTop = row * cell
        var cellBottom = cellTop + cell
        var margin = 20
        var y = glide.place(view)
        if (cellTop - margin < y)
            y = cellTop - margin
        else if (cellBottom + margin > y + view.height)
            y = cellBottom + margin - view.height
        glide.to(view, y)
    }

    Glide {
        id: glide
        objectName: "glide"
    }

    // The button of the selected game is above the covers, and beside the list. Going there selects nothing else.
    function headsForStage(across, down) {
        if (!host.stage.shown)
            return false
        if (host.shell.viewName === "List")
            return across > Math.abs(down) * 0.5
        return down < -Math.abs(across) * 0.5
    }

    // One for the whole view: a card that is entered and one that is left do not tell in a fixed order.
    HoverHandler {
        enabled: stack.gamesShown

        // Where the pointer is heading, over the last few steps.
        property point last: Qt.point(-1, -1)
        property real across: 0
        property real down: 0

        // A pointer that lies still selects nothing, also when covers come to lie below it.
        property point seen: Qt.point(-1, -1)

        onHoveredChanged: {
            last = Qt.point(-1, -1)
            across = down = 0
        }
        onPointChanged: {
            var now = point.position
            // In the window, because this item moves when the header comes or goes.
            var at = point.scenePosition
            var moved = seen.x >= 0 && (at.x !== seen.x || at.y !== seen.y)
            if (hovered)
                seen = Qt.point(at.x, at.y)
            if (last.x >= 0) {
                across = across * 0.6 + now.x - last.x
                down = down * 0.6 + now.y - last.y
            }
            last = Qt.point(now.x, now.y)
            var view = stack.libraryView()
            var place = stack.mapToItem(view, point.position)
            if (!moved || !hovered || !view.contains(place))
                return
            var card = view.itemAt(place.x + view.contentX, place.y + view.contentY)
            if (card)
                host.input.pointAt(card.objectName, stack.headsForStage(across, down))
        }
    }

    Item {
        id: libraryFocus
        objectName: "libraryFocus"
        width: 1
        height: 1
        focus: true
    }

    Item {
        id: posterClip
        y: host.shell.viewName === "List" ? 0 : host.stage.coverTop + 3
        width: parent.width
        height: host.shell.viewName === "List" ? 0 : Math.max(0, stack.height - y)
        visible: host.shell.viewName !== "List" && stack.gamesShown
        clip: true

        // What only some cards have. The Loader of a card holds its words.
        Component {
            id: cardBadge

            Item {
                Rectangle {
                    y: 1
                    width: posterGrid.badgeSide
                    height: width
                    radius: width / 2
                    color: theme.hintBar
                    opacity: 0.55
                }

                Rectangle {
                    width: posterGrid.badgeSide
                    height: width
                    radius: width / 2
                    color: word === "Patched" ? theme.stripPatched.ground : theme.primary

                    FIcon {
                        anchors.centerIn: parent
                        icon: word === "Patched" ? "check" : "download"
                        iconSize: Math.round(posterGrid.badgeSide * 0.68)
                        ink: theme.onPrimary
                    }
                }
            }
        }

        Component {
            id: cardWords

            Item {
                readonly property var strip: word === "Ready" ? theme.stripReady
                    : word === "Patched" ? theme.stripPatched
                    : word === "Missing" ? theme.stripMissing : theme.stripOther

                Rectangle {
                    x: posterGrid.ring - host.library.stripOverhang
                    y: posterGrid.ring + posterGrid.coverHeight - 14 - host.library.stripHeight
                    width: posterGrid.coverWidth + 2 * host.library.stripOverhang
                    height: host.library.stripHeight
                    color: strip.ground

                    Text {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        anchors.leftMargin: 11
                        anchors.rightMargin: 8
                        text: host.library.stripText(word)
                        textFormat: Text.PlainText
                        color: strip.ink
                        elide: Text.ElideRight
                        font.family: theme.fontFamily
                        font.pixelSize: 14
                        font.weight: 700
                    }
                }

                Text {
                    x: posterGrid.ring
                    y: posterGrid.coverHeight + 2 * posterGrid.ring
                    width: posterGrid.coverWidth
                    height: host.library.titleHeight
                    text: title
                    textFormat: Text.PlainText
                    color: installed ? theme.textPrimary : theme.textMuted
                    wrapMode: Text.Wrap
                    elide: Text.ElideRight
                    maximumLineCount: 2
                    font.family: theme.fontFamily
                    font.pixelSize: 15
                    font.weight: 700
                }
            }
        }

        GridView {
            id: posterGrid
            objectName: host.shell.viewName === "List" ? "" : "libraryContent"
            x: host.library.margin - host.library.ringSpace
            y: 0
            width: Math.max(0, posterClip.width - x)
            height: posterClip.height
            clip: true
            cellWidth: Math.max(1, host.library.cellWidth)
            cellHeight: Math.max(1, host.library.cellHeight)
            model: host.closed || host.shell.viewName === "List" ? null : host.library.model
            boundsBehavior: Flickable.StopAtBounds
            flickableDirection: Flickable.VerticalFlick
            interactive: posterClip.visible
            focus: false
            keyNavigationEnabled: false
            highlightFollowsCurrentItem: false
            reuseItems: true
            // A card that waits for its next game does not hear what changes while this view has no list. It would come
            // back with the game that it had then, so none is kept over that time.
            onModelChanged: {
                reuseItems = false
                reuseItems = true
            }
            cacheBuffer: cellHeight * 2
            // The view keeps the current delegate after it has scrolled away. Nothing reads it.
            onCurrentIndexChanged: function () {
                if (currentIndex !== -1)
                    Qt.callLater(function () { posterGrid.currentIndex = -1 })
            }

            // Read once here. A card that asked the library itself would run Python a dozen times while it scrolls in.
            readonly property bool staged: host.library.staged
            readonly property int ring: host.library.ringSpace
            readonly property int coverWidth: host.library.coverWidth
            readonly property int coverHeight: host.library.coverHeight
            readonly property int badgeSide: Math.max(Math.round(coverWidth * 0.2), 24)
            readonly property int badgeEdge: badgeSide + Math.round(badgeSide * 0.27)
            readonly property string ringed: host.input.showsRing ? host.input.focusItem : ""

            readonly property real body: Math.ceil(count / Math.max(1, host.library.columns)) * cellHeight

            footer: Item {
                width: posterGrid.width
                height: Math.max(0, host.pages.libraryContentHeight - posterGrid.body)
            }

            delegate: Item {
                id: card
                required property int index
                required property string appId
                required property string title
                required property string statusWord
                required property string coverUrl
                required property bool selected
                required property bool installed
                required property string step
                // A card that scrolled away waits here for its next game. It is nobody's until then.
                property bool waits: false
                objectName: waits ? "" : "card" + appId
                width: posterGrid.cellWidth
                height: posterGrid.cellHeight
                GridView.onPooled: waits = true
                GridView.onReused: waits = false

                Cover {
                    x: posterGrid.ring
                    y: posterGrid.ring
                    width: posterGrid.coverWidth
                    height: posterGrid.coverHeight
                    address: card.waits ? "" : card.coverUrl
                }

                Loader {
                    active: posterGrid.staged && (card.statusWord === "Ready" || card.statusWord === "Patched")
                    x: posterGrid.ring + posterGrid.coverWidth - posterGrid.badgeEdge
                    y: posterGrid.ring + posterGrid.coverHeight - posterGrid.badgeEdge
                    sourceComponent: cardBadge
                    property string word: card.statusWord
                }

                Loader {
                    active: !posterGrid.staged
                    sourceComponent: cardWords
                    property string title: card.title
                    property string word: card.statusWord
                    property bool installed: card.installed
                }

                Rectangle {
                    z: 2
                    visible: border.width > 0
                    width: posterGrid.coverWidth + 2 * posterGrid.ring
                    height: posterGrid.coverHeight + 2 * posterGrid.ring
                    color: "transparent"
                    border.width: posterGrid.ringed === card.objectName && !card.waits ? host.library.ringWidth : 0
                    border.color: theme.focus
                }

                TapHandler {
                    gesturePolicy: TapHandler.DragThreshold
                    property string began: ""
                    onPressedChanged: if (pressed) began = card.appId
                    // Another game can be here by now.
                    onTapped: function () { if (began === card.appId) host.library.pressCard(began) }
                }

                Accessible.name: card.title
                Accessible.description: card.statusWord + " " + card.step
            }

            // Items are built on the next layout. A test looks them up in the same turn as the insert.
            onCountChanged: {
                if (!host.closed && height > 0)
                    forceLayout()
            }
            onOriginYChanged: contentYChanged()
            onContentYChanged: function () {
                if (objectName === "libraryContent")
                    host.pages.noteLibraryScroll(contentY - originY)
            }
            onHeightChanged: function () {
                // A stage appearing shortens the grid after the rows are inserted. Lay the
                // covers out again before the caller looks for them. A height of 0 is the
                // window closing: laying out then reads a theme that is already gone.
                if (height > 0)
                    forceLayout()
                if (objectName === "libraryContent")
                    host.pages.noteLibraryView(height)
            }
            onObjectNameChanged: function () {
                if (objectName === "libraryContent") {
                    host.pages.noteLibraryScroll(contentY - originY)
                    host.pages.noteLibraryView(height)
                }
            }
            Component.onCompleted: function () {
                if (objectName === "libraryContent")
                    host.pages.noteLibraryView(height)
            }
        }
    }

    ScrollBar {
        id: posterBar
        objectName: "posterBar"
        hoverEnabled: true
        anchors.right: parent.right
        anchors.top: posterClip.top
        anchors.bottom: posterClip.bottom
        visible: posterClip.visible && posterGrid.contentHeight > posterGrid.height + 1
        size: posterGrid.contentHeight > 0 ? Math.min(1, posterGrid.height / posterGrid.contentHeight) : 1
        contentItem: Rectangle {
            implicitWidth: 8
            radius: 4
            color: posterBar.hovered || posterBar.pressed ? theme.textDisabled : theme.elevation3
        }
        onPositionChanged: {
            if (!pressed)
                return
            var most = Math.max(0, posterGrid.contentHeight - posterGrid.height)
            glide.put(posterGrid, Math.max(0, Math.min(most, position * posterGrid.contentHeight)))
        }
    }

    Binding {
        target: posterBar
        property: "position"
        when: !posterBar.pressed
        value: posterGrid.contentHeight > 0 ? glide.at(posterGrid) / posterGrid.contentHeight : 0
    }

    Component {
        id: rowBadge

        Rectangle {
            implicitWidth: 26
            implicitHeight: 26
            radius: 13
            color: word === "Patched" ? theme.stripPatched.ground : theme.primary

            FIcon {
                anchors.centerIn: parent
                icon: word === "Patched" ? "check" : "download"
                iconSize: 18
                ink: theme.onPrimary
            }
        }
    }

    ListView {
        id: nameList
        objectName: host.shell.viewName === "List" ? "libraryContent" : ""
        x: host.library.margin - inset
        y: 3
        width: host.shell.viewName === "List" ? host.library.listWidth - x : 0
        height: host.shell.viewName === "List" ? Math.max(0, stack.height - y) : 0
        visible: host.shell.viewName === "List" && stack.gamesShown
        model: !host.closed && host.shell.viewName === "List" ? host.library.model : null
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: visible
        focus: false
        keyNavigationEnabled: false
        highlightFollowsCurrentItem: false
        reuseItems: true
        onModelChanged: { // as above
            reuseItems = false
            reuseItems = true
        }
        cacheBuffer: rowHeight * 2
        clip: true
        // The view keeps the current delegate after it has scrolled away. Nothing reads it.
        onCurrentIndexChanged: function () {
            if (currentIndex !== -1)
                Qt.callLater(function () { nameList.currentIndex = -1 })
        }

        readonly property int rowHeight: Math.max(1, host.library.cellHeight)
        readonly property int inset: host.library.rowInset
        readonly property int coverWidth: host.library.coverWidth
        readonly property int coverHeight: host.library.coverHeight
        readonly property int letters: host.shell.compact ? 16 : 18
        readonly property string ringed: host.input.showsRing ? host.input.focusItem : ""
        readonly property real body: count * rowHeight

        footer: Item {
            width: nameList.width
            height: Math.max(0, host.pages.libraryContentHeight - nameList.body)
        }

        delegate: Item {
            id: row
            required property int index
            required property string appId
            required property string title
            required property string statusWord
            required property string coverUrl
            required property bool selected
            required property bool installed
            required property string step
            property bool waits: false
            objectName: waits ? "" : "card" + appId
            width: nameList.width - 24 // the bar has its own room
            height: nameList.rowHeight
            ListView.onPooled: waits = true
            ListView.onReused: waits = false

            readonly property bool marked: statusWord === "Ready" || statusWord === "Patched"

            Cover {
                id: thumb
                x: nameList.inset
                y: (row.height - nameList.coverHeight) / 2
                width: nameList.coverWidth
                height: nameList.coverHeight
                address: row.waits ? "" : row.coverUrl
            }

            Text {
                x: nameList.inset + nameList.coverWidth + 16
                width: Math.max(0, row.width - x - 26 - 28)
                anchors.verticalCenter: parent.verticalCenter
                text: row.title
                textFormat: Text.PlainText
                color: row.installed ? theme.textPrimary : theme.textMuted
                elide: Text.ElideRight
                font.family: theme.fontFamily
                font.pixelSize: nameList.letters
                font.weight: 700
            }

            Loader {
                active: row.marked
                anchors.verticalCenter: parent.verticalCenter
                anchors.right: parent.right
                anchors.rightMargin: 14
                sourceComponent: rowBadge
                property string word: row.statusWord
            }

            Rectangle {
                anchors.fill: parent
                visible: border.width > 0
                color: "transparent"
                border.width: nameList.ringed === row.objectName && !row.waits ? host.library.ringWidth : 0
                border.color: theme.focus
            }

            TapHandler {
                gesturePolicy: TapHandler.DragThreshold
                property string began: ""
                onPressedChanged: if (pressed) began = row.appId
                // Another game can be here by now.
                onTapped: function () { if (began === row.appId) host.library.pressCard(began) }
            }

            Accessible.name: row.title
            Accessible.description: row.statusWord + " " + row.step
        }

        ScrollBar.vertical: ScrollBar {
            id: listBar
            objectName: "listBar"
            policy: ScrollBar.AsNeeded
            hoverEnabled: true
            visible: nameList.visible
            rightPadding: 5
            contentItem: Rectangle {
                implicitWidth: 8
                radius: 4
                color: listBar.hovered || listBar.pressed ? theme.textDisabled : theme.elevation3
            }
        }

        onCountChanged: {
            if (!host.closed && height > 0)
                forceLayout()
        }
        onHeightChanged: function () {
            if (height > 0)
                forceLayout()
            if (objectName === "libraryContent")
                host.pages.noteLibraryView(height)
        }
        onOriginYChanged: contentYChanged()
        onContentYChanged: function () {
            if (objectName === "libraryContent")
                host.pages.noteLibraryScroll(contentY - originY)
        }
        onObjectNameChanged: function () {
            if (objectName === "libraryContent") {
                host.pages.noteLibraryScroll(contentY - originY)
                host.pages.noteLibraryView(height)
            }
        }
    }

    Item {
        id: stagePane
        z: 4
        visible: host.stage.shown && host.stage.button !== "" && stack.gamesShown
        x: host.stage.listWidth
        y: 0
        width: Math.max(0, stack.width - x)
        height: host.shell.viewName === "List" ? stack.height : host.stage.coverTop
        enabled: visible

        readonly property real statusTop: Math.max(0, height - host.stage.textLowest - host.stage.statusHeight)
        readonly property real factsGap: host.shell.compact ? 28 : 34

        MouseArea {
            id: stageDrag
            anchors.fill: parent
            property real origin: 0
            property real startY: 0
            property bool dragged: false
            onPressed: function (mouse) {
                origin = glide.at(stack.libraryView())
                startY = mouse.y
                dragged = false
            }
            onPositionChanged: function (mouse) {
                if (!dragged && Math.abs(mouse.y - startY) < 10)
                    return
                dragged = true
                var view = stack.libraryView()
                var most = Math.max(0, view.contentHeight - view.height)
                glide.put(view, Math.max(0, Math.min(most, origin - (mouse.y - startY))))
            }
        }

        Text {
            id: stageTitle
            objectName: "stageTitle"
            x: host.stage.textMargin
            width: Math.max(1, host.stage.textAcross - host.stage.textMargin)
            wrapMode: Text.NoWrap
            text: host.stage.title
            textFormat: Text.PlainText
            color: theme.textPrimary
            font.family: theme.fontFamily
            font.pixelSize: host.stage.titleSize
            font.weight: 700
            y: stagePane.statusTop - host.stage.textGap - (host.stage.facts !== "" ? stagePane.factsGap : 0) - implicitHeight
        }

        Text {
            x: host.stage.textMargin
            width: stageTitle.width
            visible: host.stage.facts !== ""
            text: host.stage.facts
            textFormat: Text.PlainText
            color: theme.textPrimary
            elide: Text.ElideRight
            font.family: theme.fontFamily
            font.pixelSize: host.stage.factsSize
            font.weight: 700
            y: stagePane.statusTop - host.stage.textGap - implicitHeight
        }

        Rectangle {
            id: stageButton
            objectName: "stageButton"
            radius: 6
            x: host.stage.textMargin
            y: stagePane.statusTop + (host.stage.statusHeight - height) / 2
            width: Math.max(host.stage.buttonWidth, theme.minTouch)
            height: Math.max(host.stage.buttonHeight, theme.minTouch)
            color: buttonArea.containsMouse ? host.stage.buttonHover : host.stage.ink

            Text {
                anchors.centerIn: parent
                text: host.stage.button
                textFormat: Text.PlainText
                color: theme.onPrimary
                font.family: theme.fontFamily
                font.pixelSize: host.shell.compact ? 16 : 18
                font.weight: 700
            }

            MouseArea {
                id: buttonArea
                anchors.fill: parent
                hoverEnabled: true
                onClicked: host.stage.press()
            }
        }

        Text {
            id: stageWord
            x: host.stage.textMargin + stageButton.width + 20
            width: Math.max(1, host.stage.textAcross - x)
            text: host.stage.word
            textFormat: Text.PlainText
            color: host.stage.ink
            elide: Text.ElideRight
            font.family: theme.fontFamily
            font.pixelSize: host.stage.wordSize
            font.weight: 700
            y: stagePane.statusTop + host.stage.statusHeight / 2 + 5 - implicitHeight
        }

        Text {
            x: stageWord.x
            y: stagePane.statusTop + host.stage.statusHeight / 2 + 5
            width: stageWord.width
            text: host.stage.line
            textFormat: Text.PlainText
            color: theme.textPrimary
            elide: Text.ElideRight
            font.family: theme.fontFamily
            font.pixelSize: host.stage.lineSize
        }
    }

    FirstRunPage {
        anchors.fill: parent
        z: 6
    }

    EmptyWords {
        anchors.fill: parent
        z: 6
    }

    Connections {
        target: host.pages
        function onRestoreScroll(y) {
            glide.stop()
            glide.put(stack.libraryView(), y)
        }
        function onFocusWhere(zone) {
            if (zone === "LIBRARY")
                libraryFocus.forceActiveFocus()
        }
    }

    Connections {
        target: host.shell
        function onSearchEnded() {
            if (host.pages.zone === "LIBRARY")
                libraryFocus.forceActiveFocus()
        }
    }

    Connections {
        target: host.input
        function onReleaseFocus() {
            libraryFocus.forceActiveFocus()
        }
        function onReveal(name) {
            stack.revealCard(name)
        }
        function onScrollBy(delta) {
            if (host.pages.gameOpen)
                return
            glide.by(stack.libraryView(), delta)
        }
    }
}
