/** Player-to-companion signal bridge with deterministic seek and jitter handling. */
import type {WatchSignal} from './dragonWatch';
export interface PlayerSnapshot {positionMs:number;durationMs?:number;playing:boolean;buffering:boolean;ended:boolean}
const finiteNonnegative=(value:number):number=>Number.isFinite(value)?Math.max(0,value):0;
export function signalFromPlayer(snapshot:PlayerSnapshot,previous?:PlayerSnapshot):WatchSignal {
 const positionMs=finiteNonnegative(snapshot.positionMs);
 const durationMs=snapshot.durationMs!==undefined&&Number.isFinite(snapshot.durationMs)&&snapshot.durationMs>0?snapshot.durationMs:undefined;
 const base={positionMs,durationMs};
 if(snapshot.ended)return {...base,kind:'end'};
 if(snapshot.buffering)return {...base,kind:'buffer'};
 if(previous){
  const oldPosition=finiteNonnegative(previous.positionMs);
  const jump=positionMs-oldPosition;
  // A backwards jump is always a seek; forward jumps must exceed plausible playback.
  if(jump < -1200 || jump > 15000)return {...base,kind:'seek'};
 }
 if(!snapshot.playing)return {...base,kind:'pause'};
 return {...base,kind:'play'};
}

/** Project only playback state. Never copy the player, URL, frames or audio. */
export function playbackSnapshot(
  seconds: number, duration: number, playing: boolean, buffering: boolean, ended: boolean,
): PlayerSnapshot {
  return {
    positionMs: finiteNonnegative(seconds * 1000),
    durationMs: finiteNonnegative(duration * 1000) || undefined,
    playing: playing && !ended,
    buffering: buffering && !ended,
    ended,
  };
}

type PlaybackSink = (snapshot: PlayerSnapshot) => void;

export function browserPlaybackHandlers(onPlayback: PlaybackSink) {
  function report({currentTarget: video}: {currentTarget: HTMLVideoElement}) {
    const buffering = !video.paused && video.readyState < video.HAVE_FUTURE_DATA;
    onPlayback(playbackSnapshot(video.currentTime, video.duration, !video.paused, buffering, video.ended));
  }
  return {
    onLoadedMetadata: report, onPlaying: report, onPause: report,
    onTimeUpdate: report, onSeeked: report, onWaiting: report, onEnded: report,
  };
}

export function followVideoPlayer(player: import('expo-video').VideoPlayer, onPlayback: PlaybackSink) {
  const report = (ended = false) => onPlayback(playbackSnapshot(
    player.currentTime, player.duration, player.playing, player.status === 'loading', ended,
  ));
  const subscriptions = [
    player.addListener('playingChange', () => report()),
    player.addListener('statusChange', () => report()),
    player.addListener('timeUpdate', () => report()),
    player.addListener('playToEnd', () => report(true)),
  ];
  report();
  return () => subscriptions.forEach(subscription => subscription.remove());
}
