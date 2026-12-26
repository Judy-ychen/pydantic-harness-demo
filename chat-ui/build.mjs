import {build} from 'esbuild';
await build({
  entryPoints: ['chat.jsx'],
  outdir: 'dist',
  bundle: true,
  format: 'esm',
  // Keep optional diagram renderers and syntax grammars behind dynamic imports.
  splitting: true,
  chunkNames: 'chunks/[name]-[hash]',
  minify: true,
  jsx: 'automatic',
  loader: {'.woff2':'file', '.woff':'file', '.ttf':'file'},
  assetNames: '[name]-[hash]',
  define: {
    'process.env.NODE_ENV': '"production"',
    'process.env.COPILOTKIT_TELEMETRY_DISABLED': '"true"',
  },
  logLevel: 'info',
});
