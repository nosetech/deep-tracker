// frontend（Next.js）のプロセス名を `ps` で判別できる固有名にする。
// Next.js は起動後に process.title = "next-server (v...)" を代入するため、setter を無効化して書き戻しを防ぐ。
// node の --require（引数。NODE_OPTIONS ではない）で事前読み込みする。環境変数 PROCESS_TITLE が空・未設定なら何もしない。
const t = process.env.PROCESS_TITLE;
if (t) {
  process.title = t;
  Object.defineProperty(process, "title", { get: () => t, set: () => {}, configurable: true });
}
