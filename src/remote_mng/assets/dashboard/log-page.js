"use strict";

(() => {
  // A log reference uses the resource's ID. Managed jobs also need their
  // target and can pin the generation at which the resource was obtained.
  function path({kind, id, target, generation}, {offset, limit, stream, textPage = false}) {
    const query = new URLSearchParams({kind});
    if (kind === "job") {
      query.set("target", target);
      query.set("job_id", id);
      if (generation) query.set("generation", generation);
      if (textPage) query.set("text_page", "1");
    } else {
      query.set("id", id);
    }
    query.set("offset", String(offset));
    query.set("limit", String(limit));
    if (stream !== undefined) query.set("stream", stream);
    return "logs?" + query;
  }

  function describe(page, requestedOffset) {
    const offset = page.offset;
    const gap = Boolean(page.gap);
    return {
      text: page.data || "",
      offset,
      nextOffset: page.next_offset,
      baseOffset: page.base_offset,
      snapshotSize: page.snapshot_size,
      earliest: offset ?? page.start_offset,
      eof: page.eof,
      gap,
      skipped: gap || (typeof offset === "number" && offset > requestedOffset),
      truncated: Boolean(page.log_truncated),
      olderOutputMissing: gap || Boolean(page.log_truncated) || page.base_offset > 0,
      deleted: Boolean(page.logs_deleted),
      incomplete: Boolean(page.log_incomplete),
    };
  }

  globalThis.RmgLogPage = Object.freeze({path, describe});
})();
