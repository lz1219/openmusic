import { create } from 'zustand';

export const PRODUCT_THEMES = [
  { id: 'paper', label: '白红', accent: '#bb243e', canvas: '#fffdf9' },
  { id: 'graphite', label: '石墨', accent: '#efd5a4', canvas: '#141310' },
  { id: 'midnight', label: '午夜蓝', accent: '#b5c6ff', canvas: '#131a2c' },
] as const;

export type ProductTheme = typeof PRODUCT_THEMES[number]['id'];

const STORAGE_KEY = 'openmusic:product-theme';

function readTheme(): ProductTheme {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    if (stored === 'mint') return 'paper';
    return PRODUCT_THEMES.find((theme) => theme.id === stored)?.id ?? 'paper';
  } catch {
    return 'paper';
  }
}

export const useProductThemeStore = create<{
  theme: ProductTheme;
  selectTheme: (theme: ProductTheme) => void;
}>((set) => ({
  theme: readTheme(),
  selectTheme: (theme) => {
    set({ theme });
    try {
      localStorage.setItem(STORAGE_KEY, theme);
    } catch {
      // 本地存储受限时，当前页面仍可切换主题。
    }
  },
}));
