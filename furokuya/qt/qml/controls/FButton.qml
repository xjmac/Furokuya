import QtQuick
import QtQuick.Controls.Basic

// Pressed uses the hover colour, as the old buttons do.
AbstractButton {
    id: control
    property string styleName: "plain"
    property string iconName: ""
    property string forcedState: ""
    property string outlineGround: theme.primary
    property string outlineInk: theme.onPrimary

    // Basic leaves this off, so the pointer never reaches the hover colour.
    hoverEnabled: true
    enabled: forcedState !== "disabled"
    focusPolicy: forcedState === "" ? Qt.StrongFocus : Qt.NoFocus
    implicitHeight: theme.minTouch
    leftPadding: iconName !== "" && text === "" ? 0 : 14
    rightPadding: iconName !== "" && text === "" ? 0 : 14
    font.family: theme.fontFamily
    font.pixelSize: theme.fontButton
    font.weight: 500
    Accessible.name: text !== "" ? text : iconName
    Accessible.role: Accessible.Button

    readonly property string faceState: showPressed ? "pressed" : (showHover ? "hover" : "normal")
    readonly property bool showHover: forcedState === "hover" || (forcedState === "" && hovered && enabled)
    readonly property bool showPressed: forcedState === "pressed" || (forcedState === "" && pressed && enabled)
    // A dialog button follows active focus. The shell draws its own ring.
    property bool followActive: true
    readonly property bool ringShown: forcedState === "focused" || (forcedState === "" && followActive && activeFocus)
    readonly property color groundColor: theme.buttonGround(styleName, faceState, outlineGround, outlineInk)
    readonly property color inkColor: theme.buttonInk(styleName, enabled, outlineGround, outlineInk)
    readonly property int edgeWidth: theme.buttonBorderWidth(styleName, outlineGround, outlineInk)
    readonly property color edgeColor: theme.buttonBorder(styleName, outlineGround, outlineInk)
    // The ring follows the resting ground. Hover is a lighter paint of the same button,
    // and a white ring disappears on the white selected colour.
    readonly property color restingGround: theme.buttonGround(styleName, "normal", outlineGround, outlineInk)
    readonly property color ringColor: theme.isLight(restingGround) ? theme.focusOnLight : theme.focus

    background: Rectangle {
        objectName: control.objectName + "Face"
        implicitHeight: theme.minTouch
        implicitWidth: theme.minTouch
        radius: theme.radius
        color: control.groundColor
        border.width: control.edgeWidth
        border.color: control.edgeColor
    }

    contentItem: Item {
        implicitHeight: theme.minTouch
        implicitWidth: row.implicitWidth
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 8
            FIcon {
                visible: control.iconName !== ""
                icon: control.iconName
                iconSize: 20
                ink: control.inkColor
            }
            Text {
                visible: control.text !== ""
                text: control.text
                color: control.inkColor
                font: control.font
                textFormat: Text.PlainText
            }
        }
    }

    Rectangle {
        z: 2
        enabled: false
        anchors.fill: parent
        anchors.margins: -theme.focusWidth
        radius: theme.radius + theme.focusWidth
        color: "transparent"
        border.width: control.ringShown ? theme.focusWidth : 0
        border.color: control.ringShown ? control.ringColor : "transparent"
    }
}
