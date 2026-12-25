import { cancelRender, continueRender, delayRender, staticFile } from 'remotion';

export const FONT = 'GF WenKai';

const handle = delayRender('Loading LXGW WenKai');
new FontFace(FONT, `url(${staticFile('fonts/LXGWWenKai-Medium.ttf')}) format('truetype')`)
  .load()
  .then((face) => {
    document.fonts.add(face);
    continueRender(handle);
  })
  .catch((e) => cancelRender(new Error(`Bundled font failed to load: ${e}`)));
