# leukste-foto

Vote site for "the best photo of the weekend": phones get two photos at a
time and tap the one they like best; a Bradley-Terry ranking picks the
winner, which the beamer reveals. One Python file on the standard library
(`app/server.py`), served at https://stem.rubenhensen.nl.

The photos are **not in git** (this repo is public). They live on the
`leukste-foto-data` volume, together with the votes and the access codes.

## Access

On first start the app makes two random codes in `/data/codes.json`:

- `https://stem.rubenhensen.nl/beheer/<beheer>`: the beamer page (QR code,
  live vote count, closing the vote and the reveal). Only this link sees the
  ranking.
- `https://stem.rubenhensen.nl/k/<toegang>`: the link in the QR code. Without
  it the site shows nothing but "scan the QR code".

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

## Start over or clean up

- New vote: delete `/data/stemmen.csv` and restart the pod.
- New codes: delete `/data/codes.json` and restart the pod.
- After the evening: remove `apps/templates/leukste-foto-folder.yaml`, this
  folder, the `https-stem` listener in `gateway/gateway.yaml` and the `stem`
  record in `dns/domains/rubenhensen.nl.yaml`. Argo CD then deletes the
  volume and the photos with it; the empty namespace stays until
  `kubectl delete namespace leukste-foto`. Get `uitslag.csv` off the volume
  first if you want to keep the result.
