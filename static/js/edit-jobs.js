// One poll per tab, regardless of how many edits are waiting. Never retry a write.
(() => {
    const app = window.MetadataRemote;
    const panel = document.getElementById('edit-jobs');
    const summary = panel.querySelector('span');
    const progress = panel.querySelector('progress');
    const notice = panel.querySelector('div');
    const pending = new Map();
    let polling = false;
    let hideTimer;
    let pollTimer;
    let previous = [];

    function notify(text) {
        clearTimeout(hideTimer);
        panel.hidden = false;
        notice.textContent = text;
        hideTimer = setTimeout(() => {
            notice.textContent = '';
            panel.hidden = !summary.textContent;
        }, 8000);
    }

    function render(active) {
        const job = active[0];
        progress.hidden = !job;
        if (job) {
            const percent = Math.floor(100 * job.done / job.total);
            const count = job.total > 1 ? ` (${job.done}/${job.total})` : '';
            summary.textContent = `${job.label} · ${percent}%${count} · ${active.length - 1} queued`;
            progress.value = percent;
        } else {
            summary.textContent = pending.size ? 'Submitting edit…' : '';
        }
        panel.hidden = !summary.textContent && !notice.textContent;
    }

    async function poll() {
        if (polling) return;
        clearTimeout(pollTimer);
        polling = true;
        let active = [];
        let retry = false;
        try {
            const query = new URLSearchParams();
            for (const id of pending.keys()) query.append('id', id);
            const snapshot = await app.API.call(`/jobs?${query}`);
            active = snapshot.active;
            for (const [id, completion] of Object.entries(snapshot.finished)) {
                const job = pending.get(id);
                pending.delete(id);
                const { code, result } = completion || {
                    code: 410, result: { error: 'Edit status expired. Check the file before retrying.' }
                };
                if (code >= 400) {
                    const error = new Error(result.message || result.error || 'Edit failed');
                    notify(error.message);
                    job.reject(Object.assign(error, { status: code, data: result }));
                } else {
                    if (result.status === 'partial') {
                        notify(`Updated ${result.filesUpdated} files; ${result.errors.length} failed.`);
                    }
                    job.resolve(result);
                }
            }
            // History belongs to the library, not the form that submitted the edit.
            if (Object.keys(snapshot.finished).length ||
                previous.some(old => !active.some(job => job.id === old.id))) {
                app.History?.Manager.loadHistory();
            }
            previous = active;
            render(active);
        } catch (error) {
            // Keep the original promises alive across transient connection failures.
            retry = pending.size > 0 || !progress.hidden;
            if (retry) summary.textContent = 'Reconnecting to edit queue…';
        } finally {
            polling = false;
            if (retry || active.length || pending.size) pollTimer = setTimeout(poll, retry ? 2000 : 500);
        }
    }

    app.EditJobs = {
        wait(id) {
            return new Promise((resolve, reject) => {
                pending.set(id, { resolve, reject });
                if (panel.hidden) render([]);
                poll();
            });
        }
    };
    poll(); // Also show edits still running after a page reload.
})();
