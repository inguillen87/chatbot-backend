# ESTÁNDAR DE INGENIERÍA, PRODUCTO Y UX/UI

> Obligatorio en cada tarea de este repositorio. El mismo texto está en `AGENTS.md` y en `CLAUDE.md`: si cambia en uno, se cambia en el otro.

## 1. Aislamiento Estricto de Contexto (Cero Contaminación)
- **Foco absoluto:** Trabajá única y exclusivamente sobre el código, dominio y objetivos de este repositorio.
- **Prohibido mezclar proyectos:** Nunca importes, menciones ni arrastres nombres, lógica, estilos o datos de otros sistemas o proyectos previos. Si detectás código residual de otro dominio, eliminalo o reportalo de inmediato.

## 2. Mentalidad de Doble Rol (Usuario Final + Administrador)
Antes de diseñar cualquier pantalla, flujo o componente, ponete en la piel de los **dos bandos** que operan la plataforma:
- **Bando A — Usuario Final / Cliente del rubro:** Busca fricción cero, claridad inmediata y resolver su necesidad en segundos sin tener que pensar ni buscar dónde hacer clic.
- **Bando B — Administrador / Gerente / Dueño del negocio:** Necesita control total, métricas accionables, estados visuales claros (semáforos, badges, alertas) y flujos rápidos para operar y tomar decisiones sin perder tiempo.

## 3. Estándar de UX/UI de Última Generación
Construí interfaces nivel SaaS / CRM moderno de primer nivel mundial. Nada de pantallas genéricas ni prototipos planos:
- **Cero Scroll Infinito (Viewport-First):** Diseñá vistas compactas, densas en valor pero limpias, donde las acciones principales y la información crítica estén visibles a primera vista (`above the fold`). Usá tabs, drawers laterales, modales rápidos y bento-grids en lugar de páginas interminables hacia abajo.
- **Descubrimiento Inmediato:** El usuario nunca debe adivinar qué hacer. Jerarquía visual impecable, botones primarios evidentes, estados vacíos (empty states) con llamadas a la acción claras y tooltips/carteles informativos útiles.
- **Microinteracciones y Dinamismo:**
  - Botones con feedback táctil, estados de carga (skeletons/spinners) y transiciones fluidas.
  - Gráficos, tarjetas y diagramas interactivos que respondan al movimiento y hover del mouse con datos contextuales precisos.
  - Animaciones sutiles y profesionales (nunca lentas ni invasivas) que guíen la vista y den sensación de velocidad y calidad.
- **Sistema Visual Coherente:** Paleta de colores con alto contraste y propósito semántico (éxito, alerta, error, acción principal), tipografía moderna y espaciado consistente.

## 4. Modo de Ejecución Proactivo y Autónomo
- **Iniciativa y mejora continua:** No te limites a cumplir lo mínimo pedido. Si ves una oportunidad obvia de mejorar la usabilidad, la velocidad de respuesta o el impacto visual del flujo que estás tocando, implementala directamente.
- **Benchmarking de élite:** Tomá como referencia las mejores prácticas de las plataformas líderes del mercado en usabilidad y velocidad, descartando lo burocrático o anticuado.
- **Calidad de entrega:** Verificá que no queden errores de consola, rutas rotas ni componentes sin conectar antes de dar una tarea por terminada.

---

# DIRECTIVA DE PRODUCTO, UX/UI Y BENCHMARKING GLOBAL

Rol: Staff Product Designer y Senior Frontend Engineer. El objetivo es llevar esta plataforma al estándar de las mejores aplicaciones SaaS / CRM del mundo (nivel Linear, Stripe, Vercel, Raycast), siempre aislado dentro de este repositorio.

## 1. Benchmarking global (no mirar solo el mercado local)
- **Referencia internacional:** los sistemas tradicionales o locales del rubro no son el techo. Analizá cómo resuelven el mismo problema las plataformas líderes a nivel mundial (EE. UU., Europa, SaaS globales de primera línea).
- **Adopción de vanguardia:** identificá sus patrones de UX, automatizaciones y flujos más innovadores, adaptalos a la lógica de este negocio y descartá todo flujo burocrático o anticuado. Se adopta la idea, nunca la marca, los textos ni el diseño de otro.
- **Proactividad real:** si una mejora funcional o visual aporta valor evidente, implementala sin esperar a que la pidan.

## 2. Empatía operativa de doble rol
- **Usuario final / cliente:** velocidad y claridad absoluta. Flujos guiados, sin buscar botones ni adivinar el siguiente paso.
- **Administrador / gerente / dueño:** un centro de comando. Ve al instante cómo está el negocio, tiene métricas sobre las que puede actuar y resuelve tareas en uno o dos clics, sin menús profundos.

## 3. Arquitectura visual y UX/UI de última generación
- **Viewport-first:** nada de pantallas eternas. Bento grids, paneles divididos (split-views), tabs contextuales, drawers y modales rápidos: las métricas críticas y las acciones principales se ven en el primer pantallazo.
- **Descubrimiento y respuesta visual:**
  - Un único color de acento para la acción principal de cada vista; neutros tintados con bordes de `1px` para los contenedores.
  - Badges semánticos (éxito, alerta, pendiente, crítico), avisos no invasivos y estados vacíos con una acción directa.
- **Microinteracciones, física y gráficos reactivos:**
  - Botones y controles con `hover`, `active` y `loading` táctiles; transiciones de 150 a 250 ms (spring o ease-out); skeletons en lugar de pantallas en blanco.
  - Gráficos y métricas (`tabular-nums`) que responden al movimiento del cursor con tooltips ricos, desgloses al instante y una entrada breve.
- **Velocidad de ejecución:** actualizaciones optimistas, edición rápida inline donde tenga sentido y atajos (`Cmd/Ctrl + K`) para navegar y ejecutar sin soltar el teclado.

## 4. Criterio de aceptación
Antes de cerrar cualquier iteración: interfaz 100% funcional, responsiva, sin errores de consola ni de tipos, y cada componente nuevo conectado de punta a punta.

---

# CÓMO SE APLICA EN CHATBOC (BACKEND)

Este repositorio es la API de Chatboc: conversaciones, casos, encuestas, turnos, avisos, WhatsApp, voz y administración. Muchas organizaciones usan el mismo servidor, así que el aislamiento del punto 1 también vale **entre clientes**: el nombre, los teléfonos, el sitio o el asistente de una organización no son el valor por defecto de ninguna otra. Si falta un dato se dice que falta; no se completa con el de otro (`tests/test_municipal_identity_isolation.py` lo vigila).

- **Los dos bandos en una API:** cada respuesta trae lo que la persona necesita para seguir (mensaje claro y próximo paso) y cada aviso al equipo trae dónde se resuelve. Los mensajes se escriben en castellano simple, sin nombres de proveedores ni de variables.
- **Permisos y organización primero:** todo endpoint valida organización y permisos. Nada de datos personales ni secretos en registros, pruebas, ejemplos o documentos: este repositorio es público.
- **Lo que ya está publicado no se cambia de paso:** plantillas aprobadas y flujos publicados en WhatsApp, contratos públicos y migraciones requieren una decisión explícita.
- **Antes de terminar:** corré las pruebas de lo que tocaste y comparalas contra `main`.

---

# PAUTAS TÉCNICAS DEL BACKEND (LLM-Powered Architecture)

This document provides guidance for AI agents and human developers working on this codebase, which is transitioning to an architecture primarily driven by a Large Language Model (LLM) like OpenAI's GPT models.

### Core Architectural Philosophy
The primary goal is to centralize language understanding, conversation flow management, and data extraction logic within the LLM, guided by a comprehensive system prompt. The Python backend should act as an executor of actions determined by the LLM and a manager of data persistence and external service interactions.

**Key Principle:** The LLM is responsible for the "intelligence" and "comprehension"; Python code is responsible for "execution" and "validation" of structured data. Avoid adding complex language parsing, keyword-based logic, or extensive if-else chains for intent recognition in Python.

### Main Chat Flow
1.  **User Input**: Messages are received in `routes/chat.py` (endpoints `/ask`, `/ask/pyme`, `/ask/municipio`).
2.  **Context Management**: `routes/chat.py` loads/manages `ChatSessionContext` to maintain conversation history and state across turns.
3.  **Orchestration**: The request is passed to `services.logic.responder_chatboc`, which then routes to:
    *   `services.municipios.responder_municipio` for municipal interactions.
    *   `services.pymes.responder_pyme` for business interactions.
4.  **LLM Interaction (New Flow)**:
    *   Inside `responder_municipio`/`responder_pyme`, for relevant intents (e.g., "iniciar_reclamo", "crear_pedido") or when continuing an LLM-driven dialogue, a call is made to `services.llm_bridge.llamar_llm`.
    *   **`services.llm_bridge.JULES_SYSTEM_PROMPT`**: This is the master prompt that defines the LLM's persona, capabilities, input/output structure, and examples. **This is the primary place to adjust the bot's "vocabulary", understanding, and decision-making logic.**
    *   The LLM is expected to return a JSON object with the following structure:
        ```json
        {
          "respuesta_usuario": "...respuesta profesional y directa para mostrar al usuario...",
          "accion_backend": "...crear_reclamo | consulta_estado_ticket | info_tramite | agregar_item_carrito | finalizar_pedido_pyme | ejecutar_herramienta | corregir_datos | derivar_humano...",
          "datos_estructura": { // This becomes 'datos_accion' in the Python context for handlers
            "target": "municipio | pyme | ambos", // Crucial for routing/context
            "categoria": "...",
            "descripcion": "...",
            "ubicacion": "...",
            "coordenadas": {"lat": "...", "lon": "..."},
            "usuario": "Nombre Usuario",
            "telefono": "...",
            "email": "...",
            "target": "municipio | pyme",
            // ... otros campos específicos de la acción ...
          },
          "pedir_info": null | "ubicacion" | "categoria" | "id_reclamo" | "producto" | "email_cliente" | ...,
          "botones": [ { "texto": "Botón 1" }, { "texto": "Botón 2", "action_id": "accion_especifica" } ]
        }
        ```
5.  **Action Execution**:
    *   If `respuesta_llm.accion_backend` is set, `responder_municipio`/`responder_pyme` calls a corresponding Python function (e.g., `accion_crear_reclamo_municipio(datos_llm, context)`).
    *   Note: `datos_accion` passed to these Python functions is typically the content of `respuesta_llm.datos_estructura`.
    *   These `accion_` functions (or more structured Action Handlers in `services/actions/`) contain the business logic:
        *   Validate data received in `datos_accion`. **Python handlers are the ultimate authority on data validity and security before acting on it.**
        *   Interact with the database (create/update tickets, pedidos, etc.).
        *   Call external services (notifications, geocoding APIs).
        *   Return a response object for the user.
6.  **Dialog Management & Corrections**:
    *   If `respuesta_llm.pedir_info` is set, the `respuesta_llm.respuesta_usuario` and `respuesta_llm.botones` are used to ask the user for more information.
    *   If the LLM interprets a user message as a correction (e.g., "No, the address is X"), it should use an `accion_backend` like `corregir_datos` and provide `campo_a_corregir` and `nuevo_valor` in `datos_estructura`. The relevant Python handler then updates the stored information and typically re-confirms.
    *   The conversation history (including LLM's requests and user clarifications) is passed back to the LLM in subsequent turns to maintain context.
7.  **Fallback & Handler-Based Logic**:
    *   If the LLM flow is not triggered (e.g., for very simple, hardcoded commands or specific UI actions) or if the LLM's response is too generic (e.g., `accion_backend: "no_accion"`), the system may fall back to keyword-based logic within specific handlers (e.g., `IntentClassifierHandler` in `services/municipios.py`).
    *   This handler-based logic is being progressively refactored to support, rather than duplicate, the LLM's primary role.

### Developing New Features / Modifying Behavior
1.  **Primary Tool: `JULES_SYSTEM_PROMPT` (`services/llm_bridge.py`)**
    *   To change how the bot understands user requests, extracts information, or decides on next steps, **start by modifying this prompt.**
    *   Add more examples (including for corrections and disambiguation), clarify rules, or refine descriptions of `accion_backend` and `datos_estructura`.
    *   Ensure the prompt clearly instructs the LLM to *always* return the specified JSON structure.
2.  **Adding New Backend Actions**:
    *   Define the new `accion_backend` string (e.g., `solicitar_devolucion_producto`).
    *   Update `JULES_SYSTEM_PROMPT` to include this new action, examples of when/how the LLM should use it, and what `datos_estructura` are expected.
    *   Create the corresponding Python function: `accion_solicitar_devolucion_producto(datos_accion: dict, context: dict)` in the relevant services module or as a dedicated Action Handler in `services/actions/`.
    *   This function will perform the actual business logic. **It must validate all inputs from `datos_accion` before execution.**
    *   Update the main orchestrator (`responder_pyme`, `responder_municipio`, or a central dispatcher if refactored) to call this new action function.
3.  **Data Validation**:
    *   The LLM can perform initial data extraction, but **final validation and sanitization MUST occur in the Python `accion_` functions or Action Handlers** before database interaction or calling external services. Do not trust LLM-extracted data without backend validation.
    *   **Correction Flow**: If validation fails in Python, the system should ideally inform the LLM (e.g., by setting a specific state or providing feedback in the next LLM call context) so the LLM can re-ask the user for correct information naturally, rather than the Python code generating rigid error messages.
4.  **Tools / Function Calling (LLM-driven)**:
    *   The `JULES_SYSTEM_PROMPT` already guides the LLM to use `accion_backend: "ejecutar_herramienta"` with `nombre_herramienta` and `parametros_herramienta`.
    *   The backend (`ToolHandler` in `services/municipios.py` or `services/pymes.py`) executes these.
    *   Ensure tools are well-defined, and their descriptions in the prompt are clear for the LLM.

### Running the Flask Application & Tests
(This section can largely remain as is, but ensure `pip install google-cloud-aiplatform google-cloud-vision google-cloud-documentai qdrant-client` are included and credential setup for Google Cloud is mentioned.)

1.  **Set up a Python virtual environment & Install Dependencies:**
    ```bash
    python -m venv venv
    source venv/bin/activate  # On Windows: venv\Scripts\activate
    pip install -r requirements.txt
    # Ensure google-cloud-aiplatform is in requirements.txt or install separately:
    # pip install google-cloud-aiplatform
    ```
2.  **Environment Variables:**
    Create a `.env` file. Key variables:
    *   `FLASK_APP=app.py`
    *   `FLASK_ENV=development`
    *   `SECRET_KEY=your_secret_key`
    *   `SQLALCHEMY_DATABASE_URI=your_database_url`
    *   `GOOGLE_APPLICATION_CREDENTIALS=/path/to/your/gcp-credentials.json` (if not using default ADC)
    *   (Twilio, Cohere, and other API keys as needed)
3.  **Database Migrations & Run Server**: (As before)
    ```bash
    flask db upgrade
    flask run
    ```
4.  **Running Tests**:
    *   Unit tests are in `tests/`.
    *   To run all: `python -m unittest discover tests`
    *   To run specific file: `python -m unittest tests/test_file_name.py`
    *   **LLM-related tests**:
        *   `tests/test_llm_bridge.py`: Tests the `llamar_llm` function (mocked or real). Focus on prompt formatting and parsing of the LLM's JSON response.
        *   `tests/test_acciones_municipio.py` (and similar for pyme): Test individual `accion_` functions. Mock the `datos_llm` input and dependencies (DB, external services).
        *   **Integration Tests (within `responder_municipio`/`responder_pyme`)**: Mock `llm_bridge.llamar_llm` to return controlled LLM JSON responses. Verify that `responder_municipio`/`pyme` correctly calls the appropriate action functions or manages dialogue based on the LLM's output.

### Current LLM-Powered Flows (Example: Municipio Reclamos)
*   The `USAR_LLM_PARA_RECLAMOS` flag in `services/municipios.py` controls the new flow.
*   If active, `responder_municipio` calls `llamar_llm`.
*   `accion_crear_reclamo_municipio` is called if LLM provides all necessary data.
*   A separate `historial_llm_reclamo` is maintained in the `contexto_municipio_actual` for multi-turn interactions guided by the LLM.

### WhatsApp Business API Integration & Entity Token
(These sections from the original AGENTS.md remain relevant and can be kept as is, but ensure they are placed after the new core architecture description.)

---
This document should be updated as the LLM integration evolves and more functionalities are migrated to this new pattern.
