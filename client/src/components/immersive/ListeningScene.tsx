import { Disc3 } from 'lucide-react';
import { getTrackKey } from '../../api/music';
import { useTrackLyrics } from '../../hooks/useTrackLyrics';
import { useSmoothPlaybackTime } from '../../hooks/useSmoothPlaybackTime';
import { filterDisplayLyrics, LYRIC_SYNC_LEAD_SEC } from '../../lib/lyricLookup';
import { findActiveLyricIndex } from '../../lib/lyricActiveIndex';
import type { ImmersiveScene } from '../../lib/immersiveScene';
import type { Song } from '../../types';
import SongCover from '../SongCover';

type SceneSong = Song & { queueId?: string };

function SceneLyrics({ song, time }: { song: SceneSong; time: number }) {
  const lyrics = filterDisplayLyrics(useTrackLyrics(song));
  const index = findActiveLyricIndex(lyrics, time + LYRIC_SYNC_LEAD_SEC);
  const current = lyrics[index];
  const upcoming = lyrics[index + 1];

  if (!lyrics.length) return <p className="om-scene-lyric-sub">暂无歌词</p>;

  return (
    <div className="om-scene-lyrics" aria-label="歌词">
      {current && (
        <div key={current.time} className="om-scene-lyric-current">
          <p>{current.text}</p>
          {current.translation && <p className="om-scene-lyric-sub">{current.translation}</p>}
        </div>
      )}
      {upcoming && <p className="om-scene-lyric-next">{upcoming.text}</p>}
    </div>
  );
}

function RoomSceneLyrics({ song }: { song: SceneSong }) {
  return <SceneLyrics song={song} time={useSmoothPlaybackTime()} />;
}

export default function ListeningScene({ scene, song, time }: {
  scene: Exclude<ImmersiveScene, 'original'>;
  song: SceneSong | null | undefined;
  time?: number;
}) {
  return (
    <section className="om-listening-scene" data-immersive-scene={scene} aria-label="沉浸播放">
      <div className="om-scene-art">
        {song ? <SongCover song={song} size="full" className="om-scene-cover" /> : <Disc3 size={76} aria-hidden="true" />}
      </div>
      <div className="om-scene-content">
        <h1>{song?.name || '等待播放'}</h1>
        {song?.artist && <p className="om-scene-artist">{song.artist}</p>}
        {song && (time === undefined
          ? <RoomSceneLyrics key={getTrackKey(song)} song={song} />
          : <SceneLyrics key={getTrackKey(song)} song={song} time={time} />)}
      </div>
    </section>
  );
}
