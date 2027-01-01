import QtQuick
import "../controls"

// Four pixels of progress, then the hints and the status line.
Column {
    id: footer
    spacing: 0

    FProgress {
        objectName: "progressBar"
        width: footer.width
        height: 4
        value: host.progress.amount
        busy: host.progress.busy
    }

    Rectangle {
        id: bar
        objectName: "hintBar"
        width: footer.width
        height: 40
        color: theme.hintBar

        HintPills {
            id: pills
            objectName: "hintPills"
            anchors.left: parent.left
            anchors.leftMargin: host.shell.margin
            anchors.verticalCenter: parent.verticalCenter
            hintModel: host.shell.hints
            onImplicitWidthChanged: footer.tellRoom()
            onXChanged: footer.tellRoom()
            onWidthChanged: footer.tellRoom()
        }

        Text {
            id: statusText
            objectName: "statusText"
            anchors.right: parent.right
            anchors.rightMargin: host.shell.margin
            anchors.verticalCenter: parent.verticalCenter
            anchors.left: pills.right
            horizontalAlignment: Text.AlignRight
            elide: Text.ElideRight
            text: host.status.barText
            color: host.status.barColor
            font.family: theme.fontFamily
            font.pixelSize: 14
            font.weight: 500
            textFormat: Text.PlainText
        }
    }

    function tellRoom() {
        if (bar.width <= 1)
            return
        var hints = Math.max(pills.width, pills.implicitWidth)
        var room = bar.width - pills.x - hints - host.shell.margin - 16
        host.status.noteRoom(Math.max(0, room))
    }

    onWidthChanged: tellRoom()
    Connections {
        target: host.shell
        function onChanged() { footer.tellRoom() }
    }
    Component.onCompleted: tellRoom()
}
