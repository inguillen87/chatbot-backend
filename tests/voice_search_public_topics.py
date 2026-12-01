"""Public-source topics only (official TDF websites consulted 01/12/2026). Lab fixture for voice search."""
NODES = {'tramites': {'id': 'tramites',
              'title': 'Trámites y justicia',
              'text': 'Información general de trámites provinciales: Registro Civil, DNI, actas, el '
                      'Ministerio de Bienestar Ciudadano y Justicia, mediación, defensa pública gratuita, '
                      'rentas, obra social, consumidor y salud. Elegí un tema.',
              'actions': []},
 'organismos': {'id': 'organismos',
                'title': 'Más organismos',
                'text': 'Rentas de la provincia (AREF), obra social (OSEF), Defensa del Consumidor y centros '
                        'de salud. Elegí uno.',
                'actions': []},
 'rc-dni': {'id': 'rc-dni',
            'title': 'DNI: nuevo ejemplar',
            'text': 'Pedís un nuevo DNI por cambio de domicilio, pérdida, robo o deterioro.\n'
                    '\n'
                    '• Dónde: delegaciones del Registro Civil de Ushuaia, Río Grande y Tolhuin.\n'
                    '• Cuándo: de 08:30 a 14:00, sin turno, por orden de llegada.\n'
                    '• Qué llevar: desde los 14 años, tu DNI si lo tenés. Menores de 14 van con madre, padre '
                    'o tutor y su DNI.\n'
                    '• El trámite es personal y presencial. El costo se consulta en el portal del RENAPER.\n'
                    '\n'
                    'Las actualizaciones de los 5 a 8 años y de los 14 años se hacen en las mismas oficinas, '
                    'sin turno.\n'
                    '\n'
                    'Confirmá horarios y requisitos con la oficina antes de ir: pueden cambiar.',
            'actions': []},
 'rc-actas': {'id': 'rc-actas',
              'title': 'Actas y partidas',
              'text': 'Pueden pedirla la persona titular o alguien más.\n'
                      '\n'
                      '• Qué enviar: copia del DNI de quien pide y del titular, y los datos de la partida '
                      '(número, tomo, folio y año).\n'
                      '• Pago: por cada acta certificada, en la página de la AREF (www.aref.gob.ar).\n'
                      '• En papel: pedila por correo o en la oficina del Registro Civil más cercana de la '
                      'provincia.\n'
                      '• Si vivís fuera de la provincia: escribí a actasrctierradelfuego@gmail.com. Te '
                      'responden con el Formulario de Solicitud de Actas. Adjuntá los DNI escaneados, los '
                      'datos de búsqueda y el comprobante de pago. Teléfono: 2901 437049.\n'
                      '\n'
                      'Confirmá horarios y requisitos con la oficina antes de ir: pueden cambiar.',
              'actions': []},
 'rc-oficinas': {'id': 'rc-oficinas',
                 'title': 'Registro Civil: oficinas',
                 'text': 'Todas atienden de lunes a viernes; la mayoría de 08:30 a 14:00 y sin turno '
                         'previo.\n'
                         '\n'
                         'Ushuaia\n'
                         '• Delegación Central: Provincia Grande 591. Tel. 2901 591451. DNI, pasaporte, '
                         'nacimientos, uniones, matrimonios y defunciones. Para inscribir recién nacidos se '
                         'pide turno.\n'
                         '• Shopping Paseo del Fuego: Perito Moreno 1460, 2º piso, de 11:00 a 16:00. Solo '
                         'DNI y pasaporte.\n'
                         '• Área Informes: Gobernador Campos 1465. Tel. 2901 421371. Actas, rectificaciones, '
                         'adición de apellido, cambio de género, entrega de DNI y pasaporte.\n'
                         '\n'
                         'Río Grande\n'
                         '• Dirección de Coordinación: Elcano 110. Tel. 2964 421994.\n'
                         '• Delegación Hospital: Ameghino 655. Tel. 2964 427104. Nacimientos y DNI cero '
                         'años.\n'
                         '• Chacra II: Prefectura Naval Argentina 333. Tel. 2964 445790. DNI y pasaporte.\n'
                         '• Chacra XIII: Hermana Ruiz 340. DNI y pasaporte.\n'
                         '• Margen Sur 2: El Puestero 50, Barrio CAP. DNI y pasaporte.\n'
                         '\n'
                         'Tolhuin\n'
                         '• Rafaela Ishton 452. Tel. 2901 492169 (solo llamadas). Correo '
                         'registrocivil.tol@tierradelfuego.gob.ar.\n'
                         '\n'
                         'Confirmá horarios y requisitos con la oficina antes de ir: pueden cambiar.',
                 'actions': []},
 'bcj-sedes': {'id': 'bcj-sedes',
               'title': 'Ministerio de Bienestar Ciudadano y Justicia',
               'text': 'Sedes de atención presencial:\n'
                       '\n'
                       '• Ushuaia: San Martín 450, planta baja. De 08:30 a 15:30. Tel. (02901) 4414250.\n'
                       '• Río Grande: Vicente López 111. De 08:30 a 15:30.\n'
                       '• Tolhuin: Lucas Bridges 342. De 09:00 a 14:00.\n'
                       '\n'
                       'Áreas: Centros de Cuidado, Personas Mayores, Niñez y Adolescencias, Género y '
                       'Diversidad, Derechos Humanos e Igualdad, Discapacidad, Juventudes, Deportes, '
                       'Acogimiento Familiar y Programa Económico Alimentario.\n'
                       '\n'
                       'También: Registro Único de Adoptantes (inscripción, evaluación y talleres '
                       'obligatorios) e Inspección General de Justicia (sociedades, asociaciones y rúbrica '
                       'de libros).\n'
                       '\n'
                       'Confirmá horarios y requisitos con la oficina antes de ir: pueden cambiar.',
               'actions': []},
 'mediacion': {'id': 'mediacion',
               'title': 'Mediación del Poder Judicial',
               'text': 'Los centros de mediación ayudan a resolver conflictos conversando, con una persona '
                       'mediadora.\n'
                       '\n'
                       '• Ushuaia: Olegario Andrade 421. WhatsApp 2901 583066. '
                       'cedemeush@justierradelfuego.gov.ar\n'
                       '• Río Grande: Víctor Juárez esquina Néstor Rodríguez (Ruta 3, ex Campamento YPF). '
                       'WhatsApp 2964 477363. cedemerg@justierradelfuego.gov.ar\n'
                       '• Tolhuin, Casa de Justicia: Policía Fueguina 550. WhatsApp 2901 409185.\n'
                       '\n'
                       'Confirmá horarios y requisitos con la oficina antes de ir: pueden cambiar.',
               'actions': []},
 'defensoria': {'id': 'defensoria',
                'title': 'Defensa pública gratuita',
                'text': 'El Ministerio Público de la Defensa brinda patrocinio jurídico gratuito.\n'
                        '\n'
                        '• Ushuaia (Defensoría Sur): Congreso Nacional 502. Tel. 2901 441500. WhatsApp 2901 '
                        '619200.\n'
                        '• Río Grande (Defensoría Norte): Cap. de Fragata Pedro E. Giacchino 6705. Tel. 2964 '
                        '435000 (penal interno 5064, civil interno 5055).\n'
                        '• Tolhuin: Policía Fueguina 550. Tel. 2901 441500, internos 1519 y 1518.\n'
                        '\n'
                        'Este asistente no da asesoramiento legal.\n'
                        '\n'
                        'Confirmá horarios y requisitos con la oficina antes de ir: pueden cambiar.',
                'actions': []},
 'aref': {'id': 'aref',
          'title': 'AREF: rentas y pagos',
          'text': 'La Agencia de Recaudación Fueguina (AREF) cobra los impuestos y tasas de la provincia.\n'
                  '\n'
                  'Oficinas\n'
                  '• Ushuaia: Ramón Barrios 469.\n'
                  '• Río Grande: Lasserre 855.\n'
                  '• Tolhuin: Minkiol 331.\n'
                  '\n'
                  'Por internet\n'
                  '• Consultas y trámites: Ventanilla de trámites, tramites.aref.gob.ar. Cada pedido tiene '
                  'un número para seguirlo. Si no encontrás tu caso, elegí «Recaudación/Otras Consultas».\n'
                  '• Preguntas frecuentes y servicios: servicios.aref.gob.ar. Vencimientos: '
                  'aref.gob.ar/calendario.\n'
                  '\n'
                  'Pagar una tasa (VEP): en www.aref.gob.ar entrá a Autogestión → Generar VEP, elegí el '
                  'organismo y la tasa, cargá tu CUIL y nombre completo y generá el volante de pago.\n'
                  '\n'
                  'Confirmá horarios y requisitos con el organismo antes de ir: pueden cambiar.',
          'actions': []},
 'osef': {'id': 'osef',
          'title': 'OSEF: obra social',
          'text': 'La Obra Social del Estado Fueguino (OSEF) da cobertura de salud a sus afiliados.\n'
                  '\n'
                  '• Sede: Alfonsina Storni 2157, Ushuaia.\n'
                  '• Guardias: Ushuaia (2901) 611085 · Río Grande (2964) 612040 · Buenos Aires (011) '
                  '3877-7479 · Córdoba (351) 610-6110.\n'
                  '• En osef.gob.ar: afiliados, carnet y verificación de afiliado, y afiliaciones.\n'
                  '\n'
                  'Confirmá horarios y requisitos con el organismo antes de ir: pueden cambiar.',
          'actions': []},
 'consumidor': {'id': 'consumidor',
                'title': 'Defensa del Consumidor',
                'text': 'Si tuviste un problema con una compra o un servicio, podés reclamar.\n'
                        '\n'
                        '• Ushuaia: San Martín 788, 2º piso. defconsumidorush@tierradelfuego.gob.ar\n'
                        '• Río Grande: Alberdi 883. defensadelconsumidorrg@tierradelfuego.gob.ar\n'
                        '• Tolhuin: Santiago Rupatini 285. defensadelconsumidorrg@tierradelfuego.gob.ar\n'
                        'Atienden de 9 a 15.\n'
                        '\n'
                        'También podés iniciar la denuncia en la sección Denuncias de la página de Defensa '
                        'del Consumidor del Gobierno provincial.\n'
                        '\n'
                        'Confirmá horarios y requisitos con el organismo antes de ir: pueden cambiar.',
                'actions': []},
 'salud-caps': {'id': 'salud-caps',
                'title': 'Centros de salud',
                'text': 'Los Centros de Atención Primaria (CAPS) son la puerta de entrada al sistema público '
                        'de salud.\n'
                        '\n'
                        '• Ushuaia: CAPS 1 a 9.\n'
                        '• Río Grande: CAPS 1 a 7.\n'
                        '• Tolhuin: Centro Asistencial.\n'
                        '\n'
                        'Tienen medicina general y familiar, enfermería y pediatría; según el centro, '
                        'también odontología, nutrición, psicología, obstetricia, trabajo social y '
                        'fonoaudiología.\n'
                        '\n'
                        'En Tolhuin, las urgencias se atienden las 24 horas en el Hospital Modular, avenida '
                        'Los Ñires 149.\n'
                        '🚑 En una emergencia médica, llamá al 107.\n'
                        '\n'
                        'Confirmá horarios y requisitos con el organismo antes de ir: pueden cambiar.',
                'actions': []}}
