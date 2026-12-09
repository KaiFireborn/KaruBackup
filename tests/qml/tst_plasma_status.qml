import QtQuick 2.15
import QtTest 1.3
import "../../extras/kde/org.karubackup.status/contents/ui/Status.js" as Status

TestCase {
    name: "PlasmaStatus"

    function test_terminalCommandQuotesTrustedCheckout() {
        compare(Status.watchCommandFor("/tmp/Karu's & $資料/"),
                "konsole -e '/tmp/Karu'\\''s & $資料/watch_backup_status.sh'");
    }

    function test_terminalCommandRejectsInvalidCheckout() {
        compare(Status.watchCommandFor(""), "");
        compare(Status.watchCommandFor("relative/path"), "");
        compare(Status.watchCommandFor("/tmp/Karu\nBackup"), "");
    }

    function test_panelSummary_data() {
        return [
            {tag: "empty", jobs: [], state: "Idle", percent: null, additional: 0},
            {tag: "manual only", jobs: [{state: "Manual"}], state: "Idle", percent: null, additional: 0},
            {tag: "scheduled", jobs: [{state: "Scheduled"}], state: "Scheduled", percent: null, additional: 0},
            {tag: "due before scheduled", jobs: [{state: "Scheduled"}, {state: "Due"}], state: "Due", percent: null, additional: 0},
            {tag: "retry before due", jobs: [{state: "Due"}, {state: "Retry later"}], state: "Warning", percent: null, additional: 0},
            {tag: "unavailable", jobs: [{state: "Unavailable"}], state: "Warning", percent: null, additional: 0},
            {tag: "running before warning", jobs: [{state: "Retry later"}, {state: "Running", percent: null}], state: "Running", percent: null, additional: 0},
            {tag: "known sample", jobs: [{state: "Running", percent: null}, {state: "Running", percent: 0}], state: "Running", percent: 0, additional: 1},
            {tag: "first known sample", jobs: [{state: "Running", percent: 42}, {state: "Running", percent: 80}], state: "Running", percent: 42, additional: 1}
        ];
    }

    function test_panelSummary(data) {
        const summary = Status.summarize(data.jobs);
        compare(summary.state, data.state);
        compare(summary.percent, data.percent);
        compare(summary.additional, data.additional);
    }

    function test_countsKeepNonRunningStatesVisible() {
        const summary = Status.summarize([
            {state: "Running", percent: 42}, {state: "Due"}, {state: "Due"},
            {state: "Scheduled"}, {state: "Retry later"}, {state: "Manual"}, {state: "Unavailable"}
        ]);
        compare(summary.counts, {"Running": 1, "Due": 2, "Scheduled": 1, "Retry later": 1, "Manual": 1, "Unavailable": 1});
    }

    function test_tooltipEscapesJobMarkup() {
        compare(Status.escapeTooltip("<b>Home & notes</b>"), "&lt;b&gt;Home &amp; notes&lt;/b&gt;");
    }
}
