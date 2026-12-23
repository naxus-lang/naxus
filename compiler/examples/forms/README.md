# プロフィール編集

Naxus 製開発 SDK でこのディレクトリから `naxus dev` を実行します。氏名を2〜50文字で入力し、都道府県を選択して保存すると、保存時の氏名が画面に、都道府県コードと選択した有効状態がコンソールに出ます。通信は行いません。

[外部 HTML](features/profile/profile.html) と [保存処理](features/profile/profile-component.nx) は同じ [Profile](features/profile/profile.nx) を使います。`[storeForm]="ProfileState.editForm"` を外すとフォームはローカルに値を保持します。ほかに Store を使わない場合はコンストラクターと Store・ProfileState の import も外せます。App の変更はありません。

[ブラウザ試験](../../scripts/bootstrap/forms_browser.py) は両方をビルドし、同じ入力と保存結果、正規化する Action、変換中の行移動を検証します。
