/**
 * Saves Cleaning the Glass "Game Summary" emails into the NBA Drive hub as .txt files.
 *
 * Runs in YOUR Google account (Apps Script), so no credentials ever enter the repo.
 * Setup: docs/nba/ctg-game-summary.md. The pipeline only reads the folder this writes.
 *
 * File format (what outlier_nba.ingest.ctg_summary expects):
 *   Message-Id: <gmail message id>
 *   Date: <ISO-8601 UTC, when Gmail received it>
 *   From: <sender>
 *   Subject: Game Summary: M/D/YY
 *   <blank line>
 *   <plain-text body>
 */

// 1. Create a folder CTG_GAME_SUMMARY inside NBA_Active on Drive and paste its ID here.
const FOLDER_ID = 'PASTE_CTG_GAME_SUMMARY_FOLDER_ID';
const QUERY = 'from:ben@sm.cleaningtheglass.com subject:"Game Summary"';
const MAX_RUNTIME_MS = 5 * 60 * 1000; // Apps Script stops a run at 6 minutes

function _fileName(msg) {
  const m = /Game Summary:\s*(\d{1,2})\/(\d{1,2})\/(\d{2})/.exec(msg.getSubject());
  const day = m
    ? '20' + m[3] + '-' + ('0' + m[1]).slice(-2) + '-' + ('0' + m[2]).slice(-2)
    : 'unknown-date';
  return 'GAME_SUMMARY_' + day + '_' + msg.getId() + '.txt';
}

function _content(msg) {
  const received = Utilities.formatDate(msg.getDate(), 'UTC', "yyyy-MM-dd'T'HH:mm:ss'Z'");
  return [
    'Message-Id: ' + msg.getId(),
    'Date: ' + received,
    'From: ' + msg.getFrom(),
    'Subject: ' + msg.getSubject(),
    '',
    msg.getPlainBody(),
  ].join('\n');
}

/** Saves any message not already in the folder. Returns how many were written. */
function _saveThreads(threads, folder) {
  let saved = 0;
  threads.forEach(function (thread) {
    thread.getMessages().forEach(function (msg) {
      const name = _fileName(msg);
      if (folder.getFilesByName(name).hasNext()) return; // idempotent
      folder.createFile(name, _content(msg), MimeType.PLAIN_TEXT);
      saved += 1;
    });
  });
  return saved;
}

/** Daily trigger target: the newest 50 threads. Safe to run any number of times. */
function saveNewSummaries() {
  const folder = DriveApp.getFolderById(FOLDER_ID);
  const saved = _saveThreads(GmailApp.search(QUERY, 0, 50), folder);
  console.log('saved ' + saved + ' new Game Summary emails');
}

/** One-time historical load. Re-run it until it logs "done"; each run resumes safely. */
function backfillAll() {
  const folder = DriveApp.getFolderById(FOLDER_ID);
  const started = Date.now();
  let start = 0;
  let total = 0;
  for (;;) {
    const threads = GmailApp.search(QUERY, start, 50);
    if (threads.length === 0) {
      console.log('done: saved ' + total + ' emails this run');
      return;
    }
    total += _saveThreads(threads, folder);
    start += threads.length;
    if (Date.now() - started > MAX_RUNTIME_MS) {
      console.log('time limit: saved ' + total + ' so far; run backfillAll again');
      return;
    }
  }
}

/** Run once: installs a daily trigger at 8am in the script's timezone (email lands ~6am ET). */
function installDailyTrigger() {
  ScriptApp.newTrigger('saveNewSummaries').timeBased().everyDays(1).atHour(8).create();
}
