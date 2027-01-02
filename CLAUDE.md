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

# CÓMO SE APLICA EN CHATBOC (BACKEND)

Este repositorio es la API de Chatboc: conversaciones, casos, encuestas, turnos, avisos, WhatsApp, voz y administración. Muchas organizaciones usan el mismo servidor, así que el aislamiento del punto 1 también vale **entre clientes**: el nombre, los teléfonos, el sitio o el asistente de una organización no son el valor por defecto de ninguna otra. Si falta un dato se dice que falta; no se completa con el de otro (`tests/test_municipal_identity_isolation.py` lo vigila).

- **Los dos bandos en una API:** cada respuesta trae lo que la persona necesita para seguir (mensaje claro y próximo paso) y cada aviso al equipo trae dónde se resuelve. Los mensajes se escriben en castellano simple, sin nombres de proveedores ni de variables.
- **Permisos y organización primero:** todo endpoint valida organización y permisos. Nada de datos personales ni secretos en registros, pruebas, ejemplos o documentos: este repositorio es público.
- **Lo que ya está publicado no se cambia de paso:** plantillas aprobadas y flujos publicados en WhatsApp, contratos públicos y migraciones requieren una decisión explícita.
- **Antes de terminar:** corré las pruebas de lo que tocaste y comparalas contra `main`.

---

# PAUTAS TÉCNICAS

La arquitectura, el flujo de conversación y cómo sumar acciones están al final de [`AGENTS.md`](./AGENTS.md). Leelas antes de tocar código: también son obligatorias.
