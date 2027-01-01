import QtQuick
import QtQuick.Controls.Basic
import "../../furokuya/qt/qml/controls"

// The shared buttons in every state, and the bars. Only the first column takes
// focus; the others are held in one state.
Item {
    id: gallery
    objectName: "gallery"
    property var iconNames: []
    anchors.fill: parent

    component SampleButton: FButton {
        width: 140
        focusPolicy: forcedState === "" ? Qt.StrongFocus : Qt.NoFocus
    }

    component StyleRow: Row {
        property string styleName: "plain"
        property string label: ""
        property string word: ""
        property string stem: ""
        property string outlineGround: theme.primary
        property string outlineInk: theme.onPrimary
        spacing: 6

        Text {
            width: 72
            height: theme.minTouch
            text: label
            color: theme.textSecondary
            font.family: theme.fontFamily
            font.pixelSize: 16
            font.weight: 500
            verticalAlignment: Text.AlignVCenter
            textFormat: Text.PlainText
        }
        SampleButton {
            objectName: parent.stem
            text: parent.word
            styleName: parent.styleName
            outlineGround: parent.outlineGround
            outlineInk: parent.outlineInk
        }
        SampleButton {
            objectName: parent.stem + "Hover"
            text: parent.word
            styleName: parent.styleName
            forcedState: "hover"
            outlineGround: parent.outlineGround
            outlineInk: parent.outlineInk
        }
        SampleButton {
            objectName: parent.stem + "Pressed"
            text: parent.word
            styleName: parent.styleName
            forcedState: "pressed"
            outlineGround: parent.outlineGround
            outlineInk: parent.outlineInk
        }
        SampleButton {
            objectName: parent.stem + "Focused"
            text: parent.word
            styleName: parent.styleName
            forcedState: "focused"
            outlineGround: parent.outlineGround
            outlineInk: parent.outlineInk
        }
        SampleButton {
            objectName: parent.stem + "Disabled"
            text: parent.word
            styleName: parent.styleName
            forcedState: "disabled"
            outlineGround: parent.outlineGround
            outlineInk: parent.outlineInk
        }
    }

    Column {
        x: 12
        y: 8
        spacing: 4

        Text {
            objectName: "japanese"
            text: "付録屋"
            color: theme.textPrimary
            font.family: theme.fontFamily
            font.pixelSize: theme.fontBody
            font.weight: 500
            textFormat: Text.PlainText
        }

        StyleRow { styleName: "primary"; label: "Primary"; word: "Apply patch"; stem: "btnPrimary" }
        StyleRow { styleName: "plain"; label: "Plain"; word: "Settings"; stem: "btnPlain" }
        StyleRow { styleName: "selected"; label: "Selected"; word: "Ready"; stem: "btnSelected" }
        StyleRow { styleName: "danger"; label: "Danger"; word: "Remove"; stem: "btnDanger" }
        StyleRow { styleName: "outline"; label: "Outline"; word: "Outline"; stem: "btnOutline" }

        Row {
            spacing: 6
            Text {
                width: 72
                height: theme.minTouch + 8
                text: "Strip"
                color: theme.textSecondary
                font.family: theme.fontFamily
                font.pixelSize: 16
                font.weight: 500
                verticalAlignment: Text.AlignVCenter
                textFormat: Text.PlainText
            }
            Rectangle {
                width: stripButtons.width + 8
                height: theme.minTouch + 8
                radius: theme.radius
                color: theme.stripNotice.ground
                Row {
                    id: stripButtons
                    x: 4
                    y: 4
                    spacing: 6
                    SampleButton { objectName: "btnStrip"; text: "Dismiss"; styleName: "strip" }
                    SampleButton { objectName: "btnStripHover"; text: "Dismiss"; styleName: "strip"; forcedState: "hover" }
                    SampleButton { objectName: "btnStripPressed"; text: "Dismiss"; styleName: "strip"; forcedState: "pressed" }
                    SampleButton { objectName: "btnStripFocused"; text: "Dismiss"; styleName: "strip"; forcedState: "focused" }
                    SampleButton { objectName: "btnStripDisabled"; text: "Dismiss"; styleName: "strip"; forcedState: "disabled" }
                }
            }
        }

        Row {
            spacing: 8
            height: 24
            Text {
                width: 72
                text: "Icons"
                color: theme.textSecondary
                font.family: theme.fontFamily
                font.pixelSize: 16
                font.weight: 500
                textFormat: Text.PlainText
            }
            Repeater {
                model: gallery.iconNames
                FIcon {
                    required property string modelData
                    icon: modelData
                    iconSize: 18
                    objectName: "icon" + modelData
                }
            }
        }

        Column {
            spacing: 3
            width: 280
            FProgress { objectName: "progressEmpty"; width: 280; value: 0 }
            FProgress { objectName: "progressPartial"; width: 280; value: 0.45 }
            FProgress { objectName: "progressFull"; width: 280; value: 1 }
            FProgress { objectName: "progressBusy"; width: 280; busy: true }
        }
    }
}
