import QtQuick
import QtQuick.Controls.Basic

// Filters on the left, the library's own buttons on the right. Hidden over a game or Settings.
Item {
    id: bar
    property real sortX: sortButton.mapToItem(bar, 0, sortButton.height).x
    property real sortY: sortButton.mapToItem(bar, 0, sortButton.height).y
    implicitHeight: theme.minTouch + host.shell.padTop + host.shell.padBottom + (host.shell.tabsShown ? theme.minTouch : 0)
    height: host.pages.libraryBar ? implicitHeight : 0
    visible: host.pages.libraryBar
    clip: false

    Item {
        id: tabs
        objectName: "libraryTabs"
        x: host.shell.margin
        y: host.shell.padTop
        width: parent.width - 2 * host.shell.margin
        height: host.shell.tabsShown ? theme.minTouch : 0
        visible: host.shell.tabsShown

        Row {
            anchors.verticalCenter: parent.verticalCenter
            spacing: host.shell.chipGap
            Repeater {
                model: host.library.libraries
                delegate: BareButton {
                    required property string which
                    required property string label
                    required property bool chosen
                    required property string tabName
                    objectName: tabName
                    text: label
                    chosen: chosen
                    labelSize: host.shell.labelSize
                    onClicked: host.library.openLibrary(which)
                }
            }
        }
    }

    Item {
        id: row
        x: host.shell.margin
        y: host.shell.padTop + tabs.height
        width: parent.width - 2 * host.shell.margin
        height: theme.minTouch

        Row {
            id: chips
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            spacing: host.shell.chipGap
            Repeater {
                model: host.shell.filters
                delegate: BareButton {
                    required property string fid
                    required property string label
                    required property int chipWidth
                    required property bool selected
                    required property bool shown
                    objectName: "chip" + fid.charAt(0).toUpperCase() + fid.slice(1)
                    text: label
                    chosen: selected
                    visible: shown
                    width: shown ? chipWidth : 0
                    labelSize: host.shell.labelSize
                    onClicked: host.shell.selectFilter(fid)
                }
            }
        }

        Row {
            id: actions
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            spacing: host.shell.actionGap

            BareButton {
                objectName: "btnSearch"
                iconName: "search"
                text: host.shell.words ? "Search" : ""
                width: host.shell.searchWidth
                labelSize: host.shell.labelSize
                onClicked: host.shell.focusSearch()
            }

            AbstractButton {
                id: sortButton
                objectName: "btnSort"
                width: host.shell.sortWidth
                height: theme.minTouch
                hoverEnabled: true
                onClicked: host.shell.toggleSort()
                Accessible.name: host.shell.sortValue
                Accessible.role: Accessible.Button

                // Bare, like the buttons beside it. The list that opens keeps its own card.
                background: Item {
                    Rectangle {
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        height: sortButton.hovered ? 1 : 0
                        color: theme.textPrimary
                        visible: height > 0
                    }
                }
                contentItem: Item {
                    Row {
                        anchors.centerIn: parent
                        spacing: 8
                        Text {
                            text: host.shell.sortValue
                            color: theme.textPrimary
                            font.family: theme.fontFamily
                            font.pixelSize: host.shell.labelSize
                            font.weight: 700
                            textFormat: Text.PlainText
                            anchors.verticalCenter: parent.verticalCenter
                        }
                        Canvas {
                            width: 12
                            height: 8
                            anchors.verticalCenter: parent.verticalCenter
                            onPaint: {
                                var ctx = getContext("2d")
                                ctx.reset()
                                ctx.strokeStyle = theme.textPrimary
                                ctx.lineWidth = 2
                                ctx.beginPath()
                                ctx.moveTo(1, 1)
                                ctx.lineTo(6, 6)
                                ctx.lineTo(11, 1)
                                ctx.stroke()
                            }
                            onWidthChanged: requestPaint()
                        }
                    }
                }
                Rectangle {
                    z: 2
                    anchors.fill: parent
                    anchors.margins: -theme.focusWidth
                    radius: theme.radius + theme.focusWidth
                    color: "transparent"
                    border.width: host.input.showsRing && host.input.focusItem === "btnSort" ? theme.focusWidth : 0
                    border.color: theme.focus
                }
            }

            BareButton {
                objectName: "btnView"
                iconName: host.shell.viewIcon
                width: theme.minTouch
                labelSize: host.shell.labelSize
                onClicked: host.shell.switchView()
                Accessible.name: host.shell.viewName
            }
            BareButton {
                objectName: "btnScan"
                iconName: "scan"
                text: host.shell.words ? "Scan" : ""
                width: host.shell.scanWidth
                labelSize: host.shell.labelSize
                onClicked: host.manualScan()
            }
            BareButton {
                objectName: "btnAdd"
                iconName: "plus"
                text: host.shell.words ? "Add" : ""
                width: host.shell.addWidth
                labelSize: host.shell.labelSize
                onClicked: host.openAddGame()
            }
            BareButton {
                objectName: "btnSettings"
                iconName: "sliders"
                width: theme.minTouch
                labelSize: host.shell.labelSize
                onClicked: host.openSettings()
                Accessible.name: "Settings"
            }
        }
    }
}
