export const IMMERSIVE_SCENES = [
  { id: 'aurora', label: '极光' },
  { id: 'tide', label: '深海' },
  { id: 'sunset', label: '落日' },
  { id: 'original', label: '原有动效' },
] as const;

export type ImmersiveScene = typeof IMMERSIVE_SCENES[number]['id'];

const STORAGE_KEY = 'openmusic:immersive-scene';

export function readImmersiveScene(): ImmersiveScene {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return IMMERSIVE_SCENES.find((scene) => scene.id === value)?.id ?? 'aurora';
  } catch {
    return 'aurora';
  }
}

export function writeImmersiveScene(scene: ImmersiveScene): void {
  try { localStorage.setItem(STORAGE_KEY, scene); } catch { /* 本次会话仍保留选择 */ }
}
