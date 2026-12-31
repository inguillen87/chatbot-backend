"""«perez» finds «Pérez»: the name search folds case and accents on both sides."""

import unittest

from sqlalchemy import Column, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from utils.busqueda_sql import contiene, plano

Base = declarative_base()


class Persona(Base):
    __tablename__ = "personas_busqueda_prueba"
    id = Column(Integer, primary_key=True)
    nombre = Column(String(80))


class BusquedaSinTildesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        cls.sesion = sessionmaker(bind=engine)()
        cls.sesion.add_all([
            Persona(nombre="María José Pérez"), Persona(nombre="GONZÁLEZ, RAÚL"), Persona(nombre="Hernan Nuñez"),
            Persona(nombre="Ana Peña"), Persona(nombre=None),
        ])
        cls.sesion.commit()

    def hallados(self, texto):
        return sorted(p.nombre for p in self.sesion.query(Persona).filter(contiene(Persona.nombre, texto)))

    def test_finds_a_name_without_its_accents_and_in_any_case(self):
        self.assertEqual(self.hallados("perez"), ["María José Pérez"])
        self.assertEqual(self.hallados("PÉREZ"), ["María José Pérez"])
        self.assertEqual(self.hallados("gonzalez"), ["GONZÁLEZ, RAÚL"])
        self.assertEqual(self.hallados("raul"), ["GONZÁLEZ, RAÚL"])
        self.assertEqual(self.hallados("hernán"), ["Hernan Nuñez"])
        self.assertEqual(self.hallados("maria jose"), ["María José Pérez"])

    def test_finds_the_enie_typed_on_a_keyboard_without_it_and_ignores_empty_rows(self):
        self.assertEqual(self.hallados("peña"), ["Ana Peña"])
        self.assertEqual(self.hallados("PEÑA"), ["Ana Peña"])
        self.assertEqual(self.hallados("pena"), ["Ana Peña"])
        self.assertEqual(self.hallados("nunez"), ["Hernan Nuñez"])
        self.assertEqual(self.hallados("zzz"), [])

    def test_folds_the_typed_text_the_same_way(self):
        self.assertEqual(plano("  GONZÁLEZ Ñandú "), "  gonzalez nandu ")
        self.assertEqual(plano(None), "")


if __name__ == "__main__":
    unittest.main()
