# PC-BASIC 2.0.8 - Japanese custom font support for SCREEN 8/9

This source tree includes the Japanese CJK glyph handling previously added for
SCREEN 8 and SCREEN 9, plus the --font family-priority fix.

## Using a custom font family
1. Put the custom font files in pcbasic/data/fonts/ (the installed package's
   font/ resource directory).
2. Name the files with the same family stem, for example:
       myjapanese_08.hex
       myjapanese_14.hex
       myjapanese_16.hex
   The _16.hex file should contain 16x16 Unicode glyphs for Japanese characters.
   The _08.hex and _14.hex files are optional. If they contain a Japanese glyph,
   that explicitly supplied glyph is used. Otherwise the matching 16x16 glyph
   from the selected family is reduced to the active 8- or 14-pixel cell height.
3. Start PC-BASIC with the Japanese codepage and selected font family:
       pcbasic.exe --codepage 932 --font=myjapanese

Font-family priority follows PC-BASIC's normal rule: later --font families
have priority; the built-in default family remains the fallback for missing
characters. The font family must be installed before starting PC-BASIC so that
it is included in the available --font names.

SCREEN 8: Japanese glyphs are 16x8 pixels.
SCREEN 9: Japanese glyphs are 16x14 pixels.

This is a source build. A Windows executable has not been built or tested here.
