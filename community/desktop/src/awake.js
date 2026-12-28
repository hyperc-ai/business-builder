'use strict';
// Keep the computer from going to sleep while robots work. A business collects data and trades only while the computer
// is on, so sleep stops it without a word. The screen may still turn off and lock. A closed laptop lid still sleeps.

const KIND = 'prevent-app-suspension';
const AT_WORK = new Set(['running', 'waiting_data']); // a started business's status while there is work without the member

/** Whether any business in the app's list (GET /api/businesses) is being worked on. */
function atWork(businesses) {
  return (
    Array.isArray(businesses) &&
    businesses.some((b) => b && !b.archived && (b.working || (b.active_runs || []).some((r) => r.status === 'running') || (b.started && AT_WORK.has(b.status))))
  );
}

class Awake {
  /** @param {object} blocker Electron's powerSaveBlocker */
  constructor({ blocker, log = () => {} }) {
    this.blocker = blocker;
    this.log = log;
    this.id = null;
  }

  get held() {
    return this.id !== null;
  }

  /** Hold or let go. Safe to call as often as one likes. */
  apply(on) {
    if (on === this.held) return;
    try {
      if (on) {
        this.id = this.blocker.start(KIND);
        this.log('info', 'keeping the computer awake while robots work');
      } else {
        const id = this.id;
        this.id = null;
        this.blocker.stop(id);
        this.log('info', 'the computer may sleep again');
      }
    } catch (err) {
      this.log('warn', `the computer's sleep could not be changed: ${err.message}`);
    }
  }
}

module.exports = { Awake, atWork, KIND };
