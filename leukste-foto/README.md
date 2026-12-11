# leukste-foto

Vote site for "the best photo of the weekend": phones get two photos at a
time and tap the one they like best; a Bradley-Terry ranking picks the
winner, which the beamer reveals. One Python file on the standard library
(`app/server.py`), served at https://stem.rubenhensen.nl.

The photos are **not in git** (this repo is public). They live on the
`leukste-foto-data` volume, together with the votes and the access codes.

## Access

There are two ways in:

- **Scan the QR code on the beamer.** It holds the access link
  `https://stem.rubenhensen.nl/k/<toegang>`, so no password is needed.
- **Type stem.rubenhensen.nl.** That shows a login page that asks for the
  password in `/data/wachtwoord.txt`. Case and spaces are ignored; ten wrong
  tries lock a visitor out for ten minutes. The app re-reads the file when it
  changes, and a new password logs out everyone who used it. Without that file
  the plain address shows nothing but "scan the QR code".

Set the password through stdin, so it stays out of the process list:

```sh
printf %s 'the password' | kubectl -n leukste-foto exec -i deploy/leukste-foto -- sh -c 'cat > /data/wachtwoord.txt'
```

`/admin` has its own password in `/data/admin-wachtwoord.txt` (set it the
same way). It shows the vote count and resets the vote; the old votes are
kept on the volume as `stemmen-<date>-<time>.csv`. Logging in there also
unlocks the beamer, from any device. Only the beamer sees the ranking and
the access link.

The access code and a second code for the beamer are random, made on first
start in `/data/codes.json`. `https://stem.rubenhensen.nl/beheer/<beheer>`
opens the beamer without the admin password.

Both links are in the pod log:

```sh
kubectl -n leukste-foto logs deploy/leukste-foto
```

## Loading the photos

Copy a folder of `NNN.jpg` files (plus an optional `fotos.json` with labels)
onto the volume; the app picks them up without a restart:

```sh
pod=$(kubectl -n leukste-foto get pod -l app=leukste-foto -o name | cut -d/ -f2)
kubectl -n leukste-foto cp ./fotos "$pod":/data/fotos
```

## Quiz "Wie is dat?"

`/quiz/` shows a silhouette quiz on the beamer, for the admin only (log in on
`/admin`, which links to it). The page is `app/quiz.html`; its pictures are
not in git but on the volume in `/data/quiz`: `NN-s.webp` (the silhouette),
`NN.webp` (the person in colour) and `NN-f.webp` (the photo), for NN = 01 to
16. The page preloads them in question order, so the first questions are
ready first.

```sh
tar -cf - -C ./quiz-fotos . | kubectl -n leukste-foto exec -i deploy/leukste-foto -- sh -c 'mkdir -p /data/quiz && tar -xf - -C /data/quiz'
```

## Start over or clean up

- New vote: the reset button on `/admin`.
- New codes (for example when the QR link leaked): delete `/data/codes.json`
  and restart the pod.
- After the evening: remove `apps/templates/leukste-foto-folder.yaml`, this
  folder, the `https-stem` listener in `gateway/gateway.yaml` and the `stem`
  record in `dns/domains/rubenhensen.nl.yaml`. Argo CD then deletes the
  volume and the photos with it; the empty namespace stays until
  `kubectl delete namespace leukste-foto`. Get `uitslag.csv` off the volume
  first if you want to keep the result.
