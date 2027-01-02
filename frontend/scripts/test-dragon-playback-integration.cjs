'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./skeleton-forge/harness.cjs');
const bridge = load('src/features/Jeeves/companion/dragonPlayerBridge.ts');
const { EMPTY_WATCH_TIMELINE, ingestPlayerSnapshot } = load('src/features/Jeeves/companion/dragonWatchTimeline.ts');
const { watchPose } = load('src/features/Jeeves/companion/dragonWatch.ts');

test('browser video drives playback only and never forwards private media data', () => {
  let timeline = EMPTY_WATCH_TIMELINE;
  const events = bridge.browserPlaybackHandlers(snapshot => {
    assert.deepEqual(Object.keys(snapshot).sort(), ['buffering', 'durationMs', 'ended', 'playing', 'positionMs']);
    timeline = ingestPlayerSnapshot(timeline, snapshot, 100);
  });
  const video = { src: 'blob:private', textTracks: ['private'], HAVE_FUTURE_DATA: 3, readyState: 4,
    currentTime: 0, duration: 80, paused: true, ended: false };
  const send = (handler, delta) => events[handler]({currentTarget: Object.assign(video, delta)});
  send('onLoadedMetadata', {});
  send('onPlaying', {paused: false});
  send('onTimeUpdate', {currentTime: 0.25});
  send('onWaiting', {readyState: 1});
  send('onSeeked', {readyState: 4, currentTime: 40});
  send('onPause', {paused: true});
  send('onEnded', {ended: true, currentTime: 80});
  send('onPause', {});
  assert.deepEqual(timeline.events.map(e => e.signal.kind), ['pause', 'play', 'buffer', 'seek', 'pause', 'end']);
  assert.equal(watchPose(timeline.events[3].signal).progress, .5);
  assert.equal(watchPose(timeline.events.at(-1).signal).mood, 'sleepy');
  assert.ok(!JSON.stringify(timeline).includes('private'));
});

test('native player reports loading, time, completion and drops listeners when authority ends', () => {
  const history = [], handlers = new Map();
  const player = {
    currentTime: 0, duration: Infinity, status: 'loading', playing: false,
    addListener(type, fn) { handlers.set(type, fn); return {remove: () => handlers.delete(type)}; },
  };
  const close = bridge.followVideoPlayer(player, state => history.push(state));
  assert.equal(history[0].buffering, true);
  assert.equal(history[0].durationMs, undefined);
  Object.assign(player, {duration: 3, status: 'readyToPlay', playing: true});
  handlers.get('playingChange')();
  player.currentTime = 1.5;
  handlers.get('timeUpdate')();
  assert.equal(history.at(-1).positionMs, 1500);
  assert.equal(history.at(-1).durationMs, 3000);
  handlers.get('playToEnd')();
  assert.equal(history.at(-1).ended, true);
  assert.equal(history.at(-1).playing, false);
  close();
  assert.equal(handlers.size, 0);
});
