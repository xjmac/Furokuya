import QtQuick
import QtQuick.Controls.Basic
import "shell"
import "dialogs"
import "pages/loading"
import "pages/game"

ApplicationWindow {
    id: window
    objectName: "mainWindow"
    required property var theme
    required property var host

    visible: false
    title: window.theme.windowTitle
    color: window.theme.canvas
    font.family: window.theme.fontFamily
    font.pixelSize: window.theme.fontBody
    font.weight: 500

    background: Rectangle {
        objectName: "canvas"
        color: window.theme.canvas
    }

    Item {
        id: root
        anchors.fill: parent

        // The selected game, behind the header. The header itself stays clear.
        Item {
            id: stageBackdrop
            anchors.fill: parent
            visible: host.stage.shown && !host.emptyPage.shown && !host.firstRun.shown
            enabled: false

            FrameAnimation {
                running: host.stage.fading
                onTriggered: host.stage.tick()
            }

            Rectangle {
                anchors.fill: parent
                color: host.stage.ground
            }

            Image {
                id: stageBase
                x: host.stage.listWidth
                y: 0
                width: Math.max(1, parent.width - x)
                height: Math.max(1, host.stage.pictureHeight)
                visible: host.stage.baseUrl !== ""
                source: host.stage.baseUrl
                fillMode: Image.Stretch
                asynchronous: false
                cache: false
                smooth: true
            }

            Image {
                x: stageBase.x
                y: stageBase.y
                width: stageBase.width
                height: stageBase.height
                visible: host.stage.topUrl !== ""
                opacity: host.stage.fade
                source: host.stage.topUrl
                fillMode: Image.Stretch
                asynchronous: false
                cache: false
                smooth: true
            }
        }

        // The empty library, behind the header, the way the stage picture is.
        Image {
            objectName: "emptyPicture"
            width: root.width
            height: host.emptyPage.pictureHeight
            visible: host.emptyPage.shown && host.emptyPage.url !== ""
            source: host.emptyPage.url
            fillMode: Image.Pad
            verticalAlignment: Image.AlignTop
            horizontalAlignment: Image.AlignLeft
            asynchronous: false
            cache: false
            smooth: false
            enabled: false
        }

        Column {
            id: column
            anchors.fill: parent
            spacing: 0

            HeaderBar {
                id: header
                width: parent.width
            }

            SearchRow {
                id: searchRow
                width: parent.width
            }

            PageStack {
                id: pages
                width: parent.width
                height: Math.max(0, column.height - header.height - searchRow.height - notices.height - footer.height)
                onWidthChanged: reportBody()
                onHeightChanged: reportBody()
                Component.onCompleted: reportBody()
                function reportBody() {
                    if (width < 1 || height < 1)
                        return
                    // Added up, because the column moves this page only afterwards.
                    host.noteLibrary(width, height, header.height + searchRow.height)
                }
            }

            Column {
                id: notices
                width: parent.width
                spacing: 0

                NoticeStrip {
                    id: noticeLine
                    objectName: "noticeLine"
                    aliasName: "noticeStatus"
                    width: parent.width
                    fill: window.host.status.stripFill
                    ink: window.host.status.stripInk
                    lead: window.host.status.stripVisible ? window.host.status.stripLead : ""
                    rest: window.host.status.stripVisible ? window.host.status.stripRest : ""
                    action: window.host.status.stripVisible ? window.host.status.stripAction : ""
                    actionName: action === "Dismiss" ? "statusDismiss" : (action !== "" ? "statusAction" : "")
                    onActed: window.host.status.press_action()
                }

                NoticeStrip {
                    objectName: "noticeConfig"
                    width: parent.width
                    fill: window.theme.stripNotice.ground
                    ink: window.theme.stripNotice.ink
                    lead: window.host.configShown ? window.host.configLead : ""
                    rest: window.host.configShown ? window.host.configRest : ""
                    action: window.host.configShown ? "Dismiss" : ""
                    actionName: "configDismiss"
                    onActed: window.host.dismissConfig()
                }

                YellowLine {
                    objectName: "noticeUpdate"
                    says: window.host.updateNotice
                    actionName: "updateAction"
                }

                YellowLine {
                    objectName: "noticeVndb"
                    says: window.host.vndbNotice
                    actionName: "vndbAction"
                }
            }

            FooterBar {
                id: footer
                width: parent.width
            }
        }

        GamePage {
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.bottomMargin: footer.height + notices.height
        }

        SettingsPage {
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.bottomMargin: footer.height + notices.height
        }

        // Loaded with the window, so it is there when the first page opens.
        Image {
            visible: false
            source: host.lake
            asynchronous: true
        }

        PageLayer {}

        DialogLayer {}

        SortMenu {
            menuX: header.mapToItem(root, header.sortX, header.sortY).x
            menuY: header.mapToItem(root, header.sortX, header.sortY).y
        }
    }

    OpeningScreen {
    }

    onWidthChanged: window.host.shell.noteSize(width, height)
    onHeightChanged: window.host.shell.noteSize(width, height)
    Component.onCompleted: window.host.shell.noteSize(width, height)

    // Refusing this event and closing again before it returns leaves the window up.
    // The question, or the close, runs once the event has finished.
    onClosing: function (close) {
        if (window.host.closed) {
            return
        }
        close.accepted = false
        Qt.callLater(function () { window.host.requestClose() })
    }

    component YellowLine: NoticeStrip {
        required property var says
        width: parent.width
        fill: window.theme.stripNotice.ground
        ink: window.theme.stripNotice.ink
        lead: says.lead
        rest: says.rest
        action: says.action
        onActed: says.press()
    }
}
