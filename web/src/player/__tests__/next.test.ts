import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { play, setNext, stop } from '../player';

describe('player next', () => {
  let el: HTMLAudioElement;
  beforeEach(() => {
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) { el = this as HTMLAudioElement; return Promise.resolve(); });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
  });
  afterEach(() => { setNext(null); stop(); vi.restoreAllMocks(); });

  it('uses the queue callback for tracks without their own next', () => {
    const queue = vi.fn();
    setNext(queue);
    play({ id: 'a', title: 'a', url: '/a.mp3' });
    el.dispatchEvent(new Event('ended'));
    expect(queue).toHaveBeenCalledWith({ user: false });
  });

  it('a track with its own next never falls through to the queue', () => {
    const queue = vi.fn(), own = vi.fn();
    play({ id: 'b', title: 'b', url: '/b.mp3', next: own });
    setNext(queue);                                   // 别的功能后来又登记了一次
    el.dispatchEvent(new Event('ended'));
    expect(own).toHaveBeenCalledOnce();
    expect(queue).not.toHaveBeenCalled();
  });
});
