# Actualización de la biblioteca

Fecha: 2026-12-10.

La aplicación detectaba cambios del directorio y actualizaba su estado, pero mantenía en memoria la lista de reuniones ya cargada. `app/Sources/WhosaidApp/Model.swift` vuelve a consultar la lista cuando cambia el espacio de trabajo y el índice está disponible. Conserva la reunión seleccionada y, si falla la consulta, mantiene los datos anteriores. Se reutiliza el vigilante existente con su espera para agrupar eventos; no se añade sondeo periódico.

La prueba aislada de `app/Sources/WhosaidApp/SelfTest.swift` crea una reunión ficticia, actualiza el índice y comprueba que la lista cambia mientras la ventana permanece abierta y la selección se conserva. Ejecutar `./whosaid app test` para las pruebas de la biblioteca. Para repetir la prueba de interfaz desde la raíz del proyecto:

```sh
./whosaid app build
TASK_FIXTURE=$(mktemp -d "${TMPDIR:-/tmp}/whosaid-app-fixture-refresh.XXXXXX")
./app/fixture.sh "$TASK_FIXTURE"
open -n -W --env WHOSAID_APP_SELFTEST="$TASK_FIXTURE/result.txt" \
  --env WHOSAID_APP_SELFTEST_REFRESH=1 --env WHOSAID_WORKSPACE="$TASK_FIXTURE/ws" \
  --env WHOSAID_RECORDINGS="$TASK_FIXTURE/rec" --env WHOSAID_SPEAKER_DB="$TASK_FIXTURE/speakers.json" \
  --env WHOSAID_BIN="$PWD/whosaid" "$PWD/app/.build/whosaid.app"
cat "$TASK_FIXTURE/result.txt"
```

El resultado debe incluir `refresh PASS`.

La actualización depende de que el sistema notifique cambios de la carpeta y de que el índice se cree correctamente. No modifica la transcripción ni mejora la identificación de voces.

El 2026-12-11 se integró la versión 1.67.1 del proyecto en la rama y se conservaron tanto las notas de versión existentes como la entrada de esta corrección. La resolución no altera el comportamiento de la aplicación.

El 2026-12-15 se integró la versión 1.72.0 del proyecto en la rama; se conservaron las notas oficiales y la entrada de la corrección. La resolución no modifica el comportamiento.
