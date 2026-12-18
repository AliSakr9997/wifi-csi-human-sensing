# 📡 Wi-Sense AI — Device-Free Human Activity & Presence Sensing Using Wi-Fi CSI

[![Hardware Verified](https://img.shields.io/badge/Hardware-ESP32%20NodeMCU--32S-blue.svg)](file:///e:/Vli/PROJECTS/Project%202%20-%20wifi%20sensing/HANDOVER.md)
[![ESP-IDF](https://img.shields.io/badge/ESP--IDF-v5.4.4-red.svg)](https://github.com/espressif/esp-idf)
[![Python](https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12-green.svg)](https://python.org)
[![Delivery Rate](https://img.shields.io/badge/UDP%20Delivery-99.8%25-brightgreen.svg)](file:///e:/Vli/PROJECTS/Project%202%20-%20wifi%20sensing/TEAM_SETUP_AND_STATUS_REPORT.md)
[![Role 1 Certified](https://img.shields.io/badge/Role%201%20(Embedded)-100%25%20Complete-success.svg)](#role-1-embedded--csi-systems-engineer--ali-sakr)

---

## 📌 Executive Summary & Project Scope

**Wi-Sense AI** is a graduation research project that enables **device-free, non-invasive human activity recognition and indoor presence sensing** without cameras, wearables, or microphones. By measuring microscopic perturbations in Wi-Fi **Channel State Information (CSI)** between commodity microcontrollers, the system classifies human movements through physical space.

### Key Advantages
- 🔒 **Absolute Visual Privacy:** Operates strictly using RF physical layer subcarrier multipath reflections. No images or audio captured.
- 🌙 **Environment Agnostic:** Functions flawlessly in total darkness, through smoke, steam, and non-metallic partition walls.
- 🏷️ **Zero Wearables:** Targets need not carry any smartphone, tag, or sensor.
- 💰 **Ultra Low Cost:** Built on commodity **ESP32** microcontrollers ($4 each) and standard Wi-Fi routers.

### Latest Milestone — Role 2 Signal Processing Complete

The latest milestone turns the hardware-recorded CSI stream into an ML-ready dataset. It adds a six-stage cleaning pipeline (CSI parsing, null-subcarrier masking, Hampel despiking, 0.2–10 Hz Butterworth filtering, z-score normalization, and spatial PCA), validation reports comparing empty-room and walking recordings, and a sliding-window feature extractor. The resulting `data/extracted_features.csv` contains **656 labeled feature vectors with no missing values** for downstream classifier development.

### WiFall transfer study

The repository also includes a reproducible **binary Still/Motion** transfer experiment comparing public WiFall ESP32-S3 captures with the in-house ESP32-WROOM-32 recordings. It uses shared CSI parsing/features, person- and recording-disjoint evaluation, and training-only scaling; run `python tools/wifall_transfer.py --download-wifall` to download WiFall and generate the model/results. See [the experiment guide](docs/wifall-transfer.md) for the first run's results: the selected candidate missed all held-out native motion windows, so it is **not ready for dashboard deployment**. This binary task is **not fall detection**.

For the project's broader multi-class motion goal, [the WiFall similarity report](docs/wifall_similarity_report.pdf) compares the original activity taxonomies and matched walking features, and recommends how to expand native recordings before using WiFall for augmentation. Regenerate it with `python tools/generate_wifall_similarity_report.py --download-wifall`; its Markdown source is `docs/wifall_similarity_report.md`.

The [WiFall re-benchmark report](docs/wifall_rebenchmark_report.pdf) reruns the
prior report's in-domain and bidirectional transfer accuracy measures using the
shared feature pipeline and group-disjoint splits. It also reports balanced
accuracy to show the effect of class imbalance; its results are not a controlled
apples-to-apples comparison with the earlier report. Regenerate it with
`python tools/generate_wifall_rebenchmark.py` after creating the feature table.

The [WiFall-only CNN evaluation](docs/wifall_cnn_evaluation.md) uses raw
CSI-amplitude windows and leave-one-person-out testing; it does not read
in-house recordings. Run `python tools/train_wifall_cnn.py` to preprocess and
evaluate WiFall. This public dataset's radio link still differs from the
planned router-to-ESP32-S3 setup.

### Sabry ESP32-S3 router CSI motion detector

The `firmware/sabry` project connects an ESP32-S3 station named `Sabry` to a
2.4 GHz router, captures CSI from received packets, and runs an on-device
`MOVING` / `NO_MOTION` classifier trained only on a public ESP32-S3 CSI dataset.
See [the Sabry model and setup guide](docs/sabry-motion-model.md) for training,
flashing, and local Wi-Fi provisioning. No router Ethernet access or router
configuration changes are required.

---

## 🏛️ System Architecture

### Planned target CSI link

The target experiment uses the Wi-Fi router as the transmitter and an ESP32-S3
as the CSI receiver. This replaces the earlier ESP32-to-ESP32 training link;
the existing recordings do not yet validate the new radio path.

```mermaid
flowchart LR
    A["Wi-Fi Router (AP)<br/>CSI transmitter"] -->|"Router-to-ESP32-S3 CSI<br/>Human-motion channel changes"| B["ESP32-S3<br/>CSI receiver"]
    B -->|"CSI packets / capture files"| C["Host PC<br/>Parsing, cleaning & windows"]
    C --> D["Group-disjoint activity model<br/>Evaluation before deployment"]
    D --> E["CSI Sensing Studio<br/>Live inference after validation"]
```

---

## 👥 Team Roles & Responsibilities Matrix

| Role | Domain | Lead | Status | Primary Output |
| :--- | :--- | :--- | :---: | :--- |
| **Role 1** | **Embedded & CSI Systems** | **Ali Sakr** | 🟢 **100% Complete** | Hardware firmware, UDP transport, Dashboard visualizer, Multi-activity baseline datasets |
| **Role 2** | **Signal Processing & Denoising** | **Mohammed Sabry** | 🟢 **100% Complete** | Six-stage CSI cleaning pipeline, validation reports, and ML feature dataset |
| **Role 3** | **Machine Learning & Deep Learning** | *Teammate 2* | ⚪ **Ready to Start** | Windowing, feature extraction, activity classifier (Random Forest, SVM, 1D-CNN) |
| **Role 4** | **Real-Time Integration & UI** | *Teammate 3* | ⚪ **Ready to Start** | Live model inference in web studio, activity detection badges, intrusion alerts |
| **Role 5** | **Evaluation & Thesis Documentation** | *Teammate 4* | ⚪ **Ready to Start** | Geometry benchmarking (LoS vs NLoS), multi-subject tests, graduation book & IEEE paper |

---

### Detailed Role Specifications

#### 🟢 Role 1: Embedded & CSI Systems Engineer — Ali Sakr (COMPLETED)
- **Status:** **100% Hardware-Verified & Certified.**
- **Completed Deliverables:**
  1. **Transmitter Node ("Ali Board"):** ESP32 configured with ESP-IDF v5.4.4 transmitting ESP-NOW frames at **60 Hz** on Channel 11 (HT20 bandwidth). Powered autonomously from any 5V USB power bank with no PC data link required.
  2. **Receiver Node ("Ahmed Board"):** ESP32 configured to connect to the router, capture CSI, and stream it to UDP or the cloud.
  3. **High-Speed UDP Transport:** Proven **99.8% packet delivery rate** with a median jitter of 1.29 ms, resolving USB-serial UART bottleneck.
  4. **Dual-Network Isolation:** Automated scripts (`tools/fix_csi_network.bat`) assigning static IP `192.168.2.2` with zero default gateway, keeping host home Wi-Fi Internet intact.
  5. **CSI Sensing Studio Web Dashboard:** Standalone HTTP server (`tools/csi_dashboard.py` on port 8080) with Tailwind CSS v4, live 128-subcarrier visualizer, instant dataset recorder, and file analyzer.
  6. **Certified Baseline Datasets:** Recorded and audited 5 multi-activity datasets (`empty_room`, `person_sitting`, `person_walking`, `hand_wave`) totaling over 17,500 frames with 0 corruptions.

---

#### 🟢 Role 2: Signal Processing & Denoising Engineer — Mohammed Sabry (COMPLETED)
- **Objective:** Convert raw, noisy CSI amplitude and phase into clean, human-movement-specific signal representations.
- **Completed Deliverables:**
  1. **Six-stage DSP pipeline** in `tools/clean_csi_pipeline.py`: complex IQ parsing, null/guard subcarrier masking, Hampel outlier removal, zero-phase Butterworth bandpass filtering (0.2–10 Hz), z-score normalization, and spatial PCA fusion.
  2. **Validation suite** comparing empty-room and walking recordings before and after cleaning, with results in `docs/validation_report/` and figures in `docs/`.
  3. **Feature extraction engine** in `tools/extract_features.py` using 1.5-second windows and 0.5-second steps to calculate time-domain, Doppler, spatial, and RSSI features.
  4. **Role 3 handover dataset** in `data/extracted_features.csv`: 656 labeled samples, 22 features per sample, and 0 missing/NaN values.
  5. **Technical handover documentation** in `docs/role2_handover_report.md` and `docs/role2_handover_report.html`.

---

#### ⚪ Role 3: Machine Learning & Deep Learning Engineer (Teammate Task)
- **Objective:** Train, optimize, and validate machine learning models to classify human activities from preprocessed CSI features.
- **Assigned Deliverables:**
  1. **Window Segmentation:** Slice preprocessed streams into sliding windows (1.0 s to 2.0 s duration, 50% overlap).
  2. **Feature Engineering (`tools/extract_features.py`):**
     - *Time Domain:* Mean, variance, standard deviation, skewness, kurtosis, interquartile range (IQR), normalized signal energy.
     - *Frequency Domain:* Spectral entropy, dominant Doppler shift frequency, spectral centroid, energy in sub-bands (0.2–2 Hz for torso, 2–8 Hz for limbs).
  3. **Model Development (`tools/train_classifier.py`):**
     - Train baseline classical models: Random Forest, Support Vector Machine (RBF kernel), and LightGBM / XGBoost.
     - Optional Deep Learning: 1D-CNN or CNN-BiLSTM for end-to-end spectrogram classification.
  4. **Validation & Metrics:** 5-fold stratified cross-validation, confusion matrices, precision, recall, and F1-score benchmarks.

---

#### ⚪ Role 4: Real-Time Systems Integration & Application Engineer (Teammate Task)
- **Objective:** Connect the trained ML model back into the live web dashboard for real-time activity recognition and presence alarming.
- **Assigned Deliverables:**
  1. **Streaming Inference Engine:** Add a real-time sliding buffer to `tools/csi_dashboard.py` that evaluates the trained model every 250 ms.
  2. **UI Enhancements:** Display active prediction badges (`WALKING (98%)`, `SITTING (94%)`, `EMPTY (99%)`) live in the web browser.
  3. **Intruder / Fall Detection Alerting:** Add threshold-based alert triggers when sudden high-energy motion or unexpected presence is detected.
  4. **Cross-Platform Deployment:** Package the dashboard into a standalone executable or Docker container for edge devices (e.g., Raspberry Pi 4).

---

#### ⚪ Role 5: Experimental Evaluation, Field Testing & Academic Documentation Lead (Teammate Task)
- **Objective:** Rigorously validate system performance under diverse environments and author the academic graduation book.
- **Assigned Deliverables:**
  1. **Room Geometry & Environmental Testing:**
     - Line-of-Sight (LoS) vs. Non-Line-of-Sight (NLoS) evaluation.
     - Through-wall sensing test (TX outside room, RX inside).
     - Multi-subject variation tests (different body masses, walking speeds, orientations).
  2. **Academic Publication & Thesis Drafting:**
     - Prepare graduation project documentation following official university guidelines.
     - Format IEEE-style conference paper with high-resolution signal plots and confusion matrices.
     - Prepare presentation slides and live demonstration walkthrough for the examination committee.

---

## 🚀 Teammate Quick-Start Guide (Fast Handover)

Follow these steps to run the live sensing setup or develop signal processing algorithms:

### 1. Clone & Set Up Environment
```bash
git clone https://github.com/AliSakr9997/wifi-csi-human-sensing.git
cd wifi-csi-human-sensing

# Install Python dependencies
pip install -r requirements.txt
```

### 2. Connect the Physical Hardware
1. **Router:** Power on the dedicated router (`Project_CSI_Router`). Connect an Ethernet cable from **LAN 1** into your laptop.
2. **Ali Board (TX):** Plug into any 5V USB wall adapter or portable power bank anywhere in the room.
3. **Ahmed Board (RX):** Connect it to a 5V power source and configure it to join the target Wi-Fi network.
4. **Network Optimizer (Run once as Admin):**
   - Right-click `tools/fix_csi_network.bat` and select **"Run as administrator"**.
   - *(Locks Ethernet to static 192.168.2.2 with no gateway, keeping home Wi-Fi Internet working!)*

### 3. Launch the Live Dashboard
```bash
python tools/csi_dashboard.py
```
Open your browser to: **[http://localhost:8080](http://localhost:8080)**. You will see live subcarrier amplitude dynamics streaming at ~58.8 pkt/s!

### 4. Test the Preprocessing Pipeline (Role 2)
You can immediately run the preprocessing filter on the existing recorded datasets:
```bash
python tools/preprocess_csi.py data/person_walking_20261024_035105.csv
```
This generates a multi-stage filtering plot saved to `docs/preprocessed_walking_example.png`:

![CSI Preprocessing Example](docs/preprocessed_walking_example.png)

### 5. Build the Role 2 Feature Dataset

The latest milestone includes the advanced cleaning and feature extraction tools. Update the input paths in the scripts for your operating system, then run:

```bash
python tools/clean_csi_pipeline.py
python tools/extract_features.py
```

The feature matrix is written to `data/extracted_features.csv` and can be loaded directly by Role 3 classifiers.

---

## 📁 Repository Structure

```
├── data/                                 # Hardware-recorded activity datasets and ML features
│   ├── empty_room_20261024_035317.csv    # Empty room baseline
│   ├── person_sitting_20261024_034928.csv# Subtle stationary breathing / presence
│   ├── person_walking_20261024_035105.csv# Large multipath human locomotion
│   ├── hand_wave_20261024_035248.csv     # Localized arm gesture run 1
│   ├── hand_wave_20261024_040642.csv     # Localized arm gesture run 2
│   ├── csi_udp_ht20_60hz.csv             # Baseline UDP transmission audit (99.8% delivery)
│   └── extracted_features.csv             # 656 labeled, 22-feature ML samples
├── docs/                                 # Architectural specifications, reports & plots
│   ├── m2-data-quality.md                # Milestone 2 hardware quality audit
│   ├── role2_handover_report.md           # Role 2 technical handover
│   ├── validation_report/                 # Raw vs. cleaned CSI validation report
│   └── signal_cleaning_stages.png         # Six-stage pipeline visualization
├── firmware/                             # ESP-IDF firmware patches
│   └── esp-csi-m3-udp.patch              # Complete diff for esp-csi repository
├── tools/                                # Production Python utilities & dashboards
│   ├── csi_dashboard.py                  # Live Tailwind CSS v4 Sensing Studio web app
│   ├── clean_csi_pipeline.py             # Six-stage CSI cleaning and PCA pipeline
│   ├── extract_features.py               # Sliding-window ML feature extractor
│   ├── plot_30s_validation.py             # Empty-room vs. walking validation plots
│   ├── preprocess_csi.py                 # Butterworth bandpass & subcarrier filter (Role 2)
│   ├── audit_reliability.py              # Sequence, jitter, and packet delivery auditor
│   ├── fix_csi_network.bat               # Windows 1-click dual-network optimizer (Admin)
│   ├── fix_csi_network.ps1               # PowerShell network optimizer script
│   └── tailwind.js                       # Local offline Tailwind CSS runtime
├── build_flash_recv.bat                  # 1-click ESP-IDF build & flash helper for Ahmed Board
├── HANDOVER.md                           # Detailed engineering handover notes
├── TEAM_SETUP_AND_STATUS_REPORT.md       # Teammate router setup & technical status report
└── requirements.txt                      # Python dependencies
```

---

## 📜 Firmware Details

- **ESP-IDF Version:** v5.4.4 (Classic ESP32 target)
- **Wi-Fi Mode:** 2.4 GHz HT20 (20 MHz channel width), MCS0 rate
- **Channel:** Channel 11 (Fixed)
- **Transmit Protocol:** ESP-NOW 60 Hz (`1a:00:00:00:00:00`)
- **Transport:** UDP Unicast to `192.168.2.2:9000` via AP `Project_CSI_Router`

To flash Ahmed Board (RX) from clean clone:
```bash
# Apply patch to external esp-csi repo
cd firmware/esp-csi
git apply ../esp-csi-m3-udp.patch

# Build and flash using the automated helper
cd ../..
build_flash_recv.bat
```

---

## 🏆 Project Contributors & Graduation Team

- **Ali Sakr** ([@AliSakr9997](https://github.com/AliSakr9997)) — *Role 1 Lead: Embedded Systems, Firmware & CSI Acquisition*
- **Mohammed Sabry** — *Role 2 Lead: Signal Processing, Noise Filtering & Feature Engineering*
- *Teammates (Roles 3, 4, 5)*

---
*Developed as part of the Senior Graduation Project on Ambient AI Sensing.*
