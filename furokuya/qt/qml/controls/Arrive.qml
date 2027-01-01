import QtQuick

// A page that opens comes in softly, so the eye sees that it lies over what was there. It takes presses from its first
// moment on, and one that closes is gone at once, so nobody waits for this and a fast hand never sees a row of them.
NumberAnimation {
    property: "opacity"
    from: 0
    to: 1
    duration: 130
    easing.type: Easing.OutCubic
}
