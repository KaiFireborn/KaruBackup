.pragma library

function quoteArg(value) {
    return "'" + value.replace(/'/g, "'\\''") + "'";
}

function checkoutBase(path) {
    if (!path.startsWith("/") || /[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(path)) {
        return "";
    }
    return path.endsWith("/") ? path : path + "/";
}

function commandFor(path) {
    const base = checkoutBase(path);
    // The executable engine accepts a shell command, not an argument array.
    return base ? "python3 " + quoteArg(base + "src/backup_status.py")
        + " --json --jobs-dir " + quoteArg(base + "generated") : "";
}

function watchCommandFor(path) {
    const base = checkoutBase(path);
    return base ? "konsole -e " + quoteArg(base + "watch_backup_status.sh") : "";
}

function parseReport(output) {
    const report = JSON.parse(output);
    if (!report || !Number.isInteger(report.updated) || !Array.isArray(report.jobs)) {
        throw new Error("Invalid status report");
    }
    for (const job of report.jobs) {
        if (!job || ![job.name, job.destination, job.kind, job.state, job.detail].every(value => typeof value === "string")
                || (job.percent !== null && (!Number.isInteger(job.percent) || job.percent < 0 || job.percent > 100))
                || (job.eta !== null && typeof job.eta !== "string" && !Number.isInteger(job.eta))) {
            throw new Error("Invalid job status");
        }
    }
    return report;
}

function summarize(jobs) {
    const counts = {"Running": 0, "Due": 0, "Scheduled": 0, "Retry later": 0, "Manual": 0, "Unavailable": 0};
    const running = [];
    let percent = null;
    for (const job of jobs) {
        if (Object.prototype.hasOwnProperty.call(counts, job.state)) {
            counts[job.state]++;
        }
        if (job.state === "Running") {
            running.push(job);
            percent = percent ?? job.percent;
        }
    }
    const state = running.length ? "Running"
        : counts["Retry later"] || counts.Unavailable ? "Warning"
        : counts.Due ? "Due"
        : counts.Scheduled ? "Scheduled" : "Idle";
    return {state, counts, running, percent, additional: Math.max(0, running.length - 1)};
}

function escapeTooltip(text) {
    return text.replace(/[<>&]/g, char => ({"<": "&lt;", ">": "&gt;", "&": "&amp;"})[char]);
}

function destinationLabel(job) {
    const target = typeof job.target === "string" ? job.target : "";
    if (target && !target.includes("/") && !target.includes(":")) {
        return target === "judgment_enc_layer" ? "Judgment" : target;
    }
    const path = job.destination.replace(/^(rclone|sftp):/, "");
    if (path.startsWith("/")) {
        return path.match(/^\/run\/media\/[^/]+\/([^/]+)/)?.[1] ?? "";
    }
    const remote = path.match(/^([\w.@-]+):/)?.[1] ?? "";
    return remote === "judgment_enc_layer" ? "Judgment" : remote;
}
