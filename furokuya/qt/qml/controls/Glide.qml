import QtQuick

// Moves a list to where it was asked to go. A step that comes while it moves adds to the goal, so turning the wheel
// fast is one movement that gets faster, and no step is lost.
//
// Places count from the start of the list. That is not always 0 for the list itself: while the window gets another size
// it keeps the cards that are seen where they are, and puts its start above or below.
FrameAnimation {
    id: glide

    property Flickable view: null
    property real goal: 0
    property real last: 0

    function at(list) {
        return list.contentY - list.originY
    }

    function put(list, y) {
        list.contentY = list.originY + y
    }

    function most(list) {
        return Math.max(0, list.contentHeight - list.height)
    }

    // This moves the list. When something else did, such as the scroll bar, that one wins.
    function follows(list) {
        return running && list !== null && view === list && Math.abs(at(list) - last) <= 1
    }

    // Where the list will be once it stands still.
    function place(list) {
        return follows(list) ? goal : at(list)
    }

    function to(list, y) {
        goal = Math.max(0, Math.min(most(list), y))
        // A touchpad sends many small steps. They are smooth already.
        if (!follows(list) && Math.abs(goal - at(list)) < 12) {
            stop()
            put(list, goal)
            return
        }
        view = list
        last = at(list)
        if (!running)
            start()
    }

    function by(list, distance) {
        to(list, place(list) + distance)
    }

    onTriggered: {
        if (!follows(view)) {
            stop()
            return
        }
        goal = Math.min(goal, most(view))
        var next = goal + (at(view) - goal) * Math.exp(-Math.min(frameTime, 0.05) / 0.055)
        if (Math.abs(goal - next) < 0.5)
            next = goal
        put(view, next)
        last = at(view)
        if (next === goal)
            stop()
    }
}
