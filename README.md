# ArogyaSync OPD

Full-stack Outpatient Department (OPD), bilingual prescription, pharmacy dispensing, and generic medicine basket comparison platform built with FastAPI and Next.js.

## Key Features

- Role-Based OPD Workflow: Connects Reception, Nursing, Work-Up, Main Doctor, and Pharmacist views with queue management and role-scoped JWT authentication.
- Bilingual Prescriptions & HL7 FHIR R4: Supports English and Hindi dosage guidance alongside structured HL7 FHIR R4 prescription bundles.
- Schedule H1 Dispensing Guardrails: Tracks dispensing counts per item and blocks unauthorized repeat dispensing on restricted drugs (SCHEDULE_H1) while allowing eligible OTC refills.
- Patient Portal (/patient-portal): Allows lookup by registered mobile number to inspect recent prescriptions, bilingual instructions, and print/save PDF prescription sheets.
- Salt-Level Basket Price Comparator (/price-comparator): Compares generic salt and strength options across unit quantities to highlight potential cost savings.

## Project Structure

- backend/ : FastAPI API, SQLAlchemy models, dispensing rules, FHIR/bilingual endpoints, and pytest suite
- frontend/ : Next.js (App Router) OPD workspace, Patient Portal, and Basket Comparator
- .gitignore : Excludes virtual environments, build artifacts, and local database/environment files

## Local Setup

### Backend (FastAPI)

cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000

Run backend tests with pytest inside backend/.

### Frontend (Next.js)

cd frontend
npm install
npm run dev
