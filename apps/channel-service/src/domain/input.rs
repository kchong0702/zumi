/// What the user asks the harness to do to one of their runs: cancel it, or edit, delete or
/// send now a run still queued behind another.
pub(crate) enum RunAction {
    Cancel,
    Edit(String),
    Delete,
    SendNow,
}
