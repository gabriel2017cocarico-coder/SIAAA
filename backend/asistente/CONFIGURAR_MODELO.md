# Configurar el modelo local de Tati

El código del proyecto no incluye los pesos del modelo (ocupan varios GB). Cada equipo que clone el repositorio debe descargarlos con Ollama y crear el modelo institucional `sigta-ai` usando el `Modelfile` versionado aquí.

Desde la carpeta raíz del proyecto:

```powershell
ollama pull llama3.2:3b
ollama create sigta-ai -f backend/asistente/Modelfile
ollama list
```

`ollama list` debe mostrar `sigta-ai:latest`. Ollama debe estar ejecutándose mientras se usa el backend. La configuración predeterminada del backend apunta a `http://127.0.0.1:11434` y al modelo `sigta-ai`.

Si el chat responde de forma menos natural, revisar que el modelo exista (`ollama show sigta-ai`) y que Ollama esté activo. Cuando no puede conectar con el modelo o este agota el tiempo de espera, el backend usa deliberadamente un motor de respaldo más limitado. En equipos que generan lentamente, antes de iniciar Django se pueden ampliar los límites, por ejemplo:

```powershell
$env:OLLAMA_TIMEOUT = "120"
$env:OLLAMA_TIMEOUT_PRIMER_TOKEN = "120"
python manage.py runserver
```

Los pesos no deben subirse a GitHub; se descargan localmente en cada equipo. Mantener el mismo modelo base y este `Modelfile` ayuda a que las respuestas sean comparables, aunque el rendimiento y la redacción pueden variar según el hardware.
