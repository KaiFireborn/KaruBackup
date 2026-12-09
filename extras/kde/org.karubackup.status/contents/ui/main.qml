pragma ComponentBehavior: Bound

import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as Controls

import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PlasmaComponents
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasmoid
import org.kde.plasma.plasma5support as Plasma5Support
import "Status.js" as Status

PlasmoidItem {
    id: root

    readonly property string checkoutPath: String(Plasmoid.configuration["checkoutPath"] ?? "")
    readonly property string command: Status.commandFor(checkoutPath)
    readonly property string watchCommand: Status.watchCommandFor(checkoutPath)
    readonly property bool inPanel: Plasmoid.formFactor === PlasmaCore.Types.Horizontal
        || Plasmoid.formFactor === PlasmaCore.Types.Vertical
    property var report: null
    property string error: ""
    property string watchError: ""
    readonly property string message: checkoutPath === ""
        ? i18n("Set the KaruBackup checkout path in the widget settings.")
        : command === ""
            ? i18n("Use an absolute checkout path without control characters.")
            : error || (report === null ? i18n("Reading backup status…") : "")
    readonly property var jobs: report?.jobs ?? []
    readonly property var summary: Status.summarize(jobs)
    readonly property string panelState: error || (checkoutPath && !command) ? "Warning"
        : message ? "Idle" : summary.state
    readonly property string panelIcon: {
        switch (panelState) {
        case "Running": return "view-refresh-symbolic";
        case "Warning": return "state-warning-symbolic";
        case "Due": return "appointment-soon-symbolic";
        case "Scheduled": return "emblem-ok-symbolic";
        default: return "list-remove-symbolic";
        }
    }
    readonly property string panelText: {
        if (panelState === "Due") {
            return String(summary.counts.Due);
        }
        if (panelState !== "Running") {
            return "";
        }
        const progress = summary.percent === null ? "" : i18n("%1%", summary.percent);
        const additional = summary.additional ? i18nc("Additional running backup jobs", "+%1", summary.additional) : "";
        return [progress, additional].filter(Boolean).join(" ");
    }
    readonly property string tooltipBody: {
        if (message) {
            return message;
        }
        if (jobs.length === 0) {
            return i18n("No backup jobs found.");
        }
        const counts = summary.counts;
        const totals = [
            counts.Running ? i18np("%1 running job", "%1 running jobs", counts.Running) : "",
            counts.Due ? i18np("%1 due job", "%1 due jobs", counts.Due) : "",
            counts.Scheduled ? i18np("%1 scheduled job", "%1 scheduled jobs", counts.Scheduled) : "",
            counts["Retry later"] ? i18np("%1 job waiting to retry", "%1 jobs waiting to retry", counts["Retry later"]) : "",
            counts.Unavailable ? i18np("%1 unavailable job", "%1 unavailable jobs", counts.Unavailable) : "",
            counts.Manual ? i18np("%1 manual job", "%1 manual jobs", counts.Manual) : ""
        ].filter(Boolean).join(" · ");
        const preview = (summary.running.length ? summary.running : jobs).slice(0, 3);
        const lines = [totals || i18np("%1 backup job", "%1 backup jobs", jobs.length)];
        for (const job of preview) {
            const state = job.state + (job.percent === null ? "" : " " + i18n("%1%", job.percent));
            lines.push([job.name, state, job.detail].filter(Boolean).join(" · "));
        }
        return "<p>" + lines.map(Status.escapeTooltip).join("<br/>") + "</p>";
    }

    toolTipMainText: i18n("KaruBackup Status")
    toolTipSubText: root.watchError || root.tooltipBody
    preferredRepresentation: inPanel ? compactRepresentation : null

    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            text: i18n("Show Backup Jobs")
            icon.name: "view-list-details"
            visible: root.inPanel
            onTriggered: root.expanded = true
        }
    ]

    function openWatch() {
        if (!watchCommand) {
            expanded = true;
            return;
        }
        watchError = "";
        watchLauncher.connectSource(watchCommand);
    }

    onCommandChanged: {
        report = null;
        error = "";
        watchError = "";
        if (command) {
            watchdog.restart();
        } else {
            watchdog.stop();
        }
    }

    Timer {
        id: watchdog
        interval: 20000
        onTriggered: root.error = i18n("No response from the status command. Check the checkout and Python installation.")
    }

    Plasma5Support.DataSource {
        engine: "executable"
        interval: 5000
        connectedSources: root.command ? [root.command] : []

        onNewData: (source, result) => {
            if (source !== root.command) {
                return;
            }
            watchdog.restart();
            if (result["exit code"] !== 0 || result["exit status"] !== 0) {
                root.error = i18n("Status command failed. Check the checkout path and generated jobs directory.");
                return;
            }
            try {
                root.report = Status.parseReport(result.stdout);
                root.error = "";
            } catch (error) {
                root.error = i18n("The status command did not return valid job data.");
            }
        }
    }

    Plasma5Support.DataSource {
        id: watchLauncher
        engine: "executable"
        interval: 0
        onNewData: (source, result) => {
            watchLauncher.disconnectSource(source);
            if (source === root.watchCommand && (result["exit code"] !== 0 || result["exit status"] !== 0)) {
                root.watchError = i18n("Could not open the backup watch. Check that Konsole and the watch script are installed.");
                root.expanded = true;
            }
        }
    }

    compactRepresentation: PlasmaComponents.ToolButton {
        id: compact
        readonly property bool vertical: Plasmoid.formFactor === PlasmaCore.Types.Vertical
        readonly property bool showText: root.panelText !== "" && !vertical
        readonly property real iconSize: Kirigami.Units.iconSizes.small
        Layout.minimumWidth: iconSize + leftPadding + rightPadding + (showText ? spacing + panelLabel.implicitWidth : 0)
        Layout.minimumHeight: iconSize
        Layout.preferredWidth: Layout.minimumWidth
        Layout.preferredHeight: Layout.minimumHeight
        Accessible.name: root.toolTipMainText
        Accessible.description: root.message || root.panelText
        onClicked: root.openWatch()

        contentItem: RowLayout {
            spacing: compact.spacing
            Kirigami.Icon {
                source: root.panelIcon
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.maximumWidth: compact.iconSize
                Layout.maximumHeight: compact.iconSize
                Layout.alignment: Qt.AlignCenter
            }
            PlasmaComponents.Label {
                id: panelLabel
                visible: compact.showText
                text: root.panelText
                textFormat: Text.PlainText
            }
        }

        Rectangle {
            visible: root.panelState === "Running" && root.summary.percent !== null
            anchors.bottom: parent.bottom
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.margins: Kirigami.Units.smallSpacing
            height: 2
            radius: 1
            color: Qt.rgba(0.13, 0.83, 0.93, 0.22)
            Rectangle {
                width: parent.width * (root.summary.percent ?? 0) / 100
                height: parent.height
                radius: parent.radius
                color: "#22d3ee"
            }
        }
    }

    fullRepresentation: ColumnLayout {
        Layout.minimumWidth: Kirigami.Units.gridUnit * 12
        Layout.minimumHeight: Kirigami.Units.gridUnit * 8
        Layout.preferredWidth: Kirigami.Units.gridUnit * 23
        Layout.preferredHeight: Kirigami.Units.gridUnit * 20

        RowLayout {
            Layout.fillWidth: true
            Controls.Label {
                Layout.fillWidth: true
                text: i18n("KaruBackup")
                font.bold: true
                font.pointSize: Kirigami.Theme.defaultFont.pointSize + 2
            }
            Controls.Label {
                visible: root.report !== null
                text: root.report === null ? "" : Qt.formatTime(new Date(root.report.updated * 1000), "hh:mm:ss")
                opacity: 0.7
            }
            Controls.ToolButton {
                visible: !root.inPanel
                enabled: root.watchCommand !== ""
                text: i18n("Open Backup Watch")
                icon.name: "utilities-terminal"
                display: Controls.AbstractButton.IconOnly
                onClicked: root.openWatch()
            }
        }

        Controls.Label {
            Layout.fillWidth: true
            visible: text !== ""
            wrapMode: Text.Wrap
            text: root.watchError || root.message || (root.jobs.length === 0 ? i18n("No backup jobs found.") : "")
        }

        Controls.ScrollView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            Controls.ScrollBar.horizontal.policy: Controls.ScrollBar.AlwaysOff

            ListView {
                clip: true
                spacing: Kirigami.Units.smallSpacing
                model: root.error ? [] : root.jobs

                delegate: Rectangle {
                    id: row
                    required property var modelData
                    readonly property var job: modelData
                    readonly property color stateColor: {
                        switch (job.state) {
                        case "Running": return "#22d3ee";
                        case "Due": return Kirigami.Theme.neutralTextColor;
                        case "Retry later":
                        case "Unavailable": return Kirigami.Theme.negativeTextColor;
                        case "Scheduled": return Kirigami.Theme.positiveTextColor;
                        case "Manual": return Kirigami.Theme.visitedLinkColor;
                        default: return Kirigami.Theme.textColor;
                        }
                    }
                    width: ListView.view.width
                    height: content.implicitHeight + 2 * Kirigami.Units.smallSpacing
                    radius: 6
                    color: Qt.tint(Kirigami.Theme.backgroundColor, Qt.rgba(stateColor.r, stateColor.g, stateColor.b, job.state === "Running" ? 0.12 : 0.05))

                    Rectangle {
                        width: 3
                        height: parent.height - 8
                        anchors.left: parent.left
                        anchors.verticalCenter: parent.verticalCenter
                        radius: 2
                        color: row.stateColor
                    }

                    HoverHandler { id: hover }
                    Controls.ToolTip.visible: hover.hovered && Controls.ToolTip.text !== ""
                    Controls.ToolTip.delay: 700
                    Controls.ToolTip.text: [row.job.destination, row.job.detail].filter(Boolean)
                        .map(value => "<p>" + Status.escapeTooltip(value) + "</p>").join("")

                    ColumnLayout {
                        id: content
                        anchors.fill: parent
                        anchors.margins: Kirigami.Units.smallSpacing
                        anchors.leftMargin: Kirigami.Units.largeSpacing
                        spacing: 2

                    RowLayout {
                        Layout.fillWidth: true
                        Controls.Label {
                            Layout.fillWidth: true
                            text: row.job.name
                            textFormat: Text.PlainText
                            elide: Text.ElideRight
                            font.bold: true
                        }
                        Controls.Label {
                            text: row.job.state
                            textFormat: Text.PlainText
                            color: row.stateColor
                            font.bold: row.job.state === "Running"
                        }
                    }

                    Controls.Label {
                        Layout.fillWidth: true
                        visible: text !== ""
                        text: [row.job.kind, Status.destinationLabel(row.job)].filter(Boolean).join(" · ")
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        opacity: 0.8
                    }

                    Controls.Label {
                        Layout.fillWidth: true
                        visible: text !== ""
                        text: row.job.detail
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        visible: row.job.state === "Running" && row.job.percent !== null
                        Rectangle {
                            id: track
                            Layout.fillWidth: true
                            Layout.preferredHeight: 4
                            Layout.maximumHeight: 4
                            radius: 2
                            color: Qt.rgba(row.stateColor.r, row.stateColor.g, row.stateColor.b, 0.22)
                            Rectangle {
                                width: track.width * (row.job.percent ?? 0) / 100
                                height: track.height
                                radius: track.radius
                                color: row.stateColor
                            }
                        }
                        Controls.Label {
                            text: i18n("%1%", row.job.percent ?? 0)
                        }
                    }
                    }
                }
            }
        }


    }
}
