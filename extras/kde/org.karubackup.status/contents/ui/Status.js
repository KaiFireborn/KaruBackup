.pragma library

function quoteArg(value) {
    return "'" + value.replace(/'/g, "'\\''") + "'";
}

function commandFor(path) {
    if (!path.startsWith("/") || /[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(path)) {
        return "";
    }
    const base = path.endsWith("/") ? path : path + "/";
    // The executable engine accepts a shell command, not an argument array.
    return "python3 " + quoteArg(base + "src/backup_status.py")
        + " --json --jobs-dir " + quoteArg(base + "generated");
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
