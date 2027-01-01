import QtQuick
import "../controls"

// The button names on the left of a hint bar. ``sign`` is a picture; otherwise the name is letters.
Row {
    id: row
    property var hintModel: null
    spacing: 0
    width: implicitWidth

    Repeater {
        model: row.hintModel
        delegate: Row {
            id: hint
            required property string button
            required property string action
            required property string sign
            spacing: 0
            height: 24

            Rectangle {
                // A key name has the corner radius of padding on each side, and is never under 24.
                width: hint.sign !== "" ? 24 : Math.max(24, name.implicitWidth + 24)
                height: 24
                radius: 12
                color: theme.selected
                FIcon {
                    anchors.centerIn: parent
                    visible: hint.sign !== ""
                    icon: hint.sign
                    iconSize: 16
                    ink: theme.onSelected
                }
                Text {
                    id: name
                    anchors.centerIn: parent
                    visible: hint.sign === ""
                    text: hint.button
                    color: theme.onSelected
                    font.family: theme.fontFamily
                    font.pixelSize: 12
                    font.weight: 700
                    textFormat: Text.PlainText
                }
            }

            Text {
                leftPadding: 6
                rightPadding: 18
                text: hint.action
                color: theme.textSecondary
                font.family: theme.fontFamily
                font.pixelSize: 13
                font.weight: 500
                anchors.verticalCenter: parent.verticalCenter
                textFormat: Text.PlainText
            }
        }
    }
}
