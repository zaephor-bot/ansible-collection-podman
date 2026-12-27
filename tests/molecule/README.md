# Molecule scenarios

`default/` is the collection's scenario template. Until roles exist it
converges nothing but a marker file; to add a scenario for a role, copy
`default/` to `roles/<role>/molecule/<scenario>/` (the location ansible
collections use), point `converge.yml` at the role and `verify.yml` at its
assertions, and run molecule from `roles/<role>/`, which holds `molecule/`.

The `default` scenario uses the podman driver with a prebuilt image and the
ansible provisioner and verifier: molecule provisions one container from
`mirror.gcr.io/library/python:3.13-alpine` (the connection plugin runs modules with the
image's Python) and reaches it through the podman connection plugin of the
`containers.podman` collection, which `collections.yml` pins for the galaxy
dependency. Keep every image and host name a placeholder; never commit real
hostnames or credentials.

Run it from `tests/`, the directory that holds `molecule/`, so that molecule
finds `molecule/default/molecule.yml`:

```console
$ molecule test
```

The sequence is dependency, cleanup, destroy, syntax, create, prepare,
converge, idempotence, side effect, verify, cleanup, destroy: the converge
must change nothing when it runs a second time, and verify must pass.
