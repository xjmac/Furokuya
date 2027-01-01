import QtQuick
import "../controls"

// A line across the window. A problem keeps a button; a line that only needed room does not.
Rectangle {
    id: strip
    property string lead: ""
    property string rest: ""
    property string ink: theme.textPrimary
    property string action: ""
    property string actionName: ""
    property string aliasName: ""
    property color fill: theme.elevation1
    signal acted()

    color: fill
    width: parent ? parent.width : 0

    Item {
        objectName: strip.aliasName
        anchors.fill: parent
        enabled: false
        visible: strip.aliasName !== ""
    }
    visible: lead !== "" || rest !== "" || action !== ""
    implicitHeight: visible ? Math.max(theme.minTouch, texts.implicitHeight + 16) : 0
    height: visible ? implicitHeight : 0

    Row {
        anchors.fill: parent
        anchors.leftMargin: host.shell.margin
        anchors.rightMargin: host.shell.margin
        anchors.topMargin: 8
        anchors.bottomMargin: 8
        spacing: 16

        Column {
            id: texts
            width: parent.width - (strip.action !== "" ? actionButton.width + 16 : 0)
            spacing: 0
            Text {
                width: texts.width
                visible: strip.lead !== ""
                text: strip.lead
                color: strip.ink
                wrapMode: Text.Wrap
                font.family: theme.fontFamily
                font.pixelSize: 15
                font.weight: 700
                textFormat: Text.PlainText
            }
            Text {
                id: body
                objectName: strip.objectName === "noticeLine" ? "noticeText" : ""
                width: texts.width
                visible: strip.rest !== ""
                text: strip.rest
                color: strip.ink
                wrapMode: Text.Wrap
                font.family: theme.fontFamily
                font.pixelSize: 15
                font.weight: 500
                textFormat: Text.PlainText
            }
        }

        Item {
            width: actionButton.implicitWidth
            height: Math.max(actionButton.implicitHeight, theme.minTouch)
            visible: strip.action !== ""

            FButton {
                id: actionButton
                property bool heldFocus: false
                anchors.verticalCenter: parent.verticalCenter
                visible: strip.action !== ""
                text: strip.action
                styleName: "strip"
                followActive: false
                objectName: strip.actionName
                onClicked: strip.acted()
                onActiveFocusChanged: {
                    if (activeFocus)
                        heldFocus = true
                    else if (visible)
                        heldFocus = false
                }
                onVisibleChanged: {
                    if (!visible && heldFocus) {
                        heldFocus = false
                        host.refocus()
                    }
                }
            }

            Rectangle {
                anchors.fill: actionButton
                anchors.margins: -theme.focusWidth
                radius: theme.radius + theme.focusWidth
                color: "transparent"
                border.width: host.input.showsRing && host.input.focusItem === actionButton.objectName ? theme.focusWidth : 0
                border.color: theme.focus
                enabled: false
                z: 2
            }
        }
    }
}
