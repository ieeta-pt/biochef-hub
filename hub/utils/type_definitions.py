from pathlib import Path
import subprocess

SCRIPT_DIR = Path(__file__).resolve().parent

# Binary examples cannot live in this file, so they are files in examples/,
# made from the text examples by examples/make-examples.sh.
EXAMPLES_DIR = SCRIPT_DIR / "examples"

VALIDATOR_PATH = SCRIPT_DIR / "../../validation/validator"

# TYPE_DEFINITIONS = [
#     {
#         "id": "JSON",
#         "input": True,
#         "output": True,
#         "example": '{"samples":[{"id":"sample_1","condition":"control","value":12.5},{"id":"sample_2","condition":"treated","value":18.2}],"metadata":{"organism":"example","assay":"measurement"}}',
#     },
#     {
#         "id": "TEXT",
#         "input": True,
#         "output": True,
#         "example": "Hello, World",
#     },
#     {
#         "id": "FASTA",
#         "input": True,
#         "output": True,
#         "example": ">seq\nTTGCACTGACCTGAAGTCTTGGAGTATGACCGCGGCTCGGCTCTATCGAACGCTCGATCTAGCGCTATAGGTGGTGCCGAAGGCGGTCTGTCGTCGTA",
#     },
#     {
#         "id": "FASTQ",
#         "input": True,
#         "output": True,
#         "example": "@read1\nGCTAAAGACAATTACATAACATACACGTCAGCACGAAACTTGTTGGCCCAGTGTGAATCGCTTAAGGGTTAAGTAAGTGT\n+\nIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n@read2\nGCACGAAACTTGTTGGCCCAGTGTGAATCGCTTAAGGGTTAAGTAAGTGTGATGCATACGCCTTTACTTGCTGTGTCCAC\n+\nIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n@read3\nCTTAAGGGTTAAGTAAGTGTGATGCATACGCCTTTACTTGCTGTGTCCACCCCATCGGACTGGCATTTTTATTACACTCA\n+\nIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n@read4\nCCTTTACTTGCTGTGTCCACCCCATCGGACTGGCATTTTTATTACACTCAGAAACAGAACTCGGGTAATTTTGACAGGTC\n+\nIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n@read5\nTGGCATTTTTATTACACTCAGAAACAGAACTCGGGTAATTTTGACAGGTCACGCAGAGGCGCGCCCTCCTGAAGTGCGTG\n+\nIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n@read6\nTCGGGTAATTTTGACAGGTCACGCAGAGGCGCGCCCTCCTGAAGTGCGTGGACACTCGCTATGAATCTCTGATTTACCCA\n+\nIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII",
#     },
#     {
#         "id": "NUM",
#         "input": True,
#         "output": True,
#         "example": "0.123\n3.432\n2.341\n1.323\n7.538\n4.122\n0.242\n0.654\n5.633",
#     },
#     {
#         "id": "DNA",
#         "input": True,
#         "output": True,
#         "example": "CGTACGTAGCTGACTGATCGTAGCTAGCTGACTGACTAGCTGATCGTAGCTGATCGTACGTAGCTAGCTAGCTGACTAGCTGATCGTACGTAGCTGAC",
#     },
#     {
#         "id": "Multi-FASTA",
#         "input": True,
#         "output": True,
#         # Four aligned taxa with informative shared substitutions for tree tools.
#         "example": (
#             '>seq1_human\n'
#             'TTGATCCTTAATTGCGGCTTCGATTACTAAAAAACAGGGACAGCATCAACCAAACTGCTTACATTACTGTCGGCGCAACAGCGCGGAAACCGGTTGTTAA\n'
#             '>seq2_cat\n'
#             'TTGACCCTTAACTGCGGCTTCAATTACTAATAAACAGGGAAAGCATTACCCAAACTGCTTACATTACTGTCGGCGCAACAGCGCCGCAACCGATTGTTAA\n'
#             '>seq3_mouse\n'
#             'CTGACGTTTAAATGCGGCTGGAATTATTCAAAAACTGGTGAAGCATTTCCCAAGTTGCTTCCATTACAGTCTGCGGAACAGCGTCGAGAGCGATCGTAAA\n'
#             '>seq4_dog\n'
#             'CTGACGTCGAAATGCGGCTAGTATGATTAAAGAACTGGTAAAGCATTACCCAAATTGCTTCCATTACAGTCTGCGGAACAGCGTCGAAATCGATCGTAAA'
#         ),
#     },
#     {
#         "id": "EFA",
#         "input": True,
#         "output": True,
#         "example": "<none.1\n>alpha\nACGTACGTACGTACGT\n>beta\nACGTACGTTCGTACGT\n>gamma\nACGTACGTACGTTCGT\n<abc.1\n>alpha\nACGTACGTACGTACGT\n>beta\nACGTACGTTCGTACGT\n>gamma\nACGTACGTACGTTCGT",
#     },
#     {
#         "id": "BIN",
#         "input": True,
#         "output": True,
#         "example": "0\n1\n0",
#     },
#     {
#         "id": "RNA",
#         "input": True,
#         "output": True,
#         "example": "CGUACGUAGCUGACUGAUCGAUGCUACGUAGCUGACGUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUAGCUA",
#     },
#     {
#         "id": "AminoAcids",
#         "input": True,
#         "output": True,
#         "example": "ACDEFGHIKLMNPQRSTVWY" * 5,
#     },
#     {
#         "id": "PackagedFASTQ",
#         "input": True,
#         "output": True,
#         # "example": "",
#     },
#     {
#         "id": "POS",
#         "input": True,
#         "output": False,
#     },
#     {
#         "id": "SVG",
#         "input": False,
#         "output": True,
#         "example": "<svg width='100' height='100'><rect width='100' height='100' style='fill:blue'/></svg>",
#     },
#     {
#         "id": "Group",
#         "input": False,
#         "output": True,
#         # "example": ""
#     },
#     {
#         "id": "VCF",
#         "input": True,
#         "output": True,
#         "example": (
#             "##fileformat=VCFv4.2\n"
#             "##contig=<ID=seq,length=98>\n"
#             "##FILTER=<ID=PASS,Description=\"All filters passed\">\n"
#             "##FORMAT=<ID=GT,Number=1,Type=String,Description=\"Genotype\">\n"
#             "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tsample\n"
#             "seq\t10\t.\tC\tA\t60\tPASS\t.\tGT\t0/1"
#         ),
#     },
#     {
#         "id": "BCF",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.bcf",
#     },
#     {
#         "id": "SAM",
#         "input": True,
#         "output": True,
#         "example": (
#             "@HD\tVN:1.6\tSO:queryname\n"
#             "@SQ\tSN:seq\tLN:98\n"
#             "read1\t99\tseq\t1\t60\t40M\t=\t59\t98\tTTGCACTGACCTGAAGTCTTGGAGTATGACCGCGGCTCGG\tIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII\n"
#             "read1\t147\tseq\t59\t60\t40M\t=\t1\t-98\tCTAGCGCTATAGGTGGTGCCGAAGGCGGTCTGTCGTCGTA\tIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIIII"
#         ),
#     },
#     {
#         "id": "BAI",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.bam.bai",
#     },
#     {
#         "id": "MMI",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.mmi",
#     },
#     {
#         "id": "CSI",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.bcf.csi",
#     },
#     {
#         "id": "FAI",
#         "input": True,
#         "output": True,
#         "example": "seq\t98\t5\t98\t99",
#     },
#     {
#         "id": "BAM",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.bam",
#     },
#     {
#         "id": "CRAM",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.cram",
#     },
#     {
#         "id": "BIGBED",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.bb",
#     },
#     {
#         "id": "BIGWIG",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.bw",
#     },
#     {
#         "id": "FMD",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.fmd",
#     },
#     {
#         "id": "YAK",
#         "input": True,
#         "output": True,
#         "kind": "binary",
#         "example_file": "example.yak",
#     },
#     {
#         "id": "BED",
#         "input": True,
#         "output": True,
#         "example": "seq\t0\t10\nseq1\t0\t20",
#     },
#     {
#         "id": "CLUSTAL",
#         "input": True,
#         "output": True,
#         "example": "CLUSTAL format alignment by MAFFT (v7.526)\n\n\nseq1            ACGTACGTAC-GTACGT\nseq2            ACGTACGAACTGTACGT\nseq3            ACGTACGTAC-GTACGA\n                ******* ** ***** \n",
#     },
#     {
#         "id": "SND",
#         "input": True,
#         "output": True,
#         "example": "#sample\tgene1\tgene2\tgene3\ncellA\t0.95\t0\t1.2\ncellB\t0\t0.31\t0.8\ncellC\t1.1\t0.07\t0",
#     },
#     {
#         "id": "GFF",
#         "input": True,
#         "output": True,
#         "example": "seq\t.\tgene\t1\t30\t.\t+\t.\tID=gene1\nseq\t.\tmRNA\t1\t30\t.\t+\t.\tID=tx1;Parent=gene1\nseq\t.\texon\t1\t30\t.\t+\t.\tParent=tx1\nseq\t.\tCDS\t1\t30\t.\t+\t0\tParent=tx1",
#     },
#     {
#         "id": "GTF",
#         "input": True,
#         "output": True,
#         "example": 'seq\tStringTie\ttranscript\t1\t30\t1000\t+\t.\tgene_id "gene1"; transcript_id "tx1"; FPKM "12.34";\nseq\tStringTie\texon\t1\t30\t1000\t+\t.\tgene_id "gene1"; transcript_id "tx1"; exon_number "1";',
#     },
#     {
#         "id": "PAF",
#         "input": True,
#         "output": True,
#         "example": "queryA\t500\t10\t490\t+\ttargetA\t1000\t100\t580\t470\t480\t60\nqueryB\t300\t0\t300\t-\ttargetA\t1000\t650\t950\t290\t300\t60",
#     },
#     {
#         "id": "GFA",
#         "input": True,
#         "output": True,
#         "example": "H\tVN:Z:1.0\nS\ts1\tACGTACGTACGT\nS\ts2\tTTACGTACGTAC\nL\ts1\t+\ts2\t+\t4M\nP\tp1\ts1+,s2+\t*",
#     },
#     {
#         "id": "RGFA",
#         "input": True,
#         "output": True,
#         "example": (
#             "S\ts1\tACGTACGTAC\tSN:Z:seq\tSO:i:0\tSR:i:0\n"
#             "S\ts2\tGGGGGCCCCC\tSN:Z:seq\tSO:i:10\tSR:i:0\n"
#             "S\ts3\tTTTTTAAAAATT\tSN:Z:alt\tSO:i:0\tSR:i:1\n"
#             "S\ts4\tCATGCATGCA\tSN:Z:seq\tSO:i:20\tSR:i:0\n"
#             "L\ts1\t+\ts2\t+\t0M\tSR:i:0\n"
#             "L\ts2\t+\ts4\t+\t0M\tSR:i:0\n"
#             "L\ts1\t+\ts3\t+\t0M\tSR:i:1\n"
#             "L\ts3\t+\ts4\t+\t0M\tSR:i:1"
#         ),
#     },
#     {
#         "id": "GAF",
#         "input": True,
#         "output": True,
#         "example": "read1\t600\t153\t446\t+\t>s1>s2\t600\t153\t446\t293\t293\t60\nread1\t600\t10\t148\t+\t>s1\t300\t160\t298\t138\t138\t60",
#     },
#     {
#         "id": "WIG",
#         "input": True,
#         "output": True,
#         "example": "variableStep chrom=seq span=5\n1\t1.5\n11\t3",
#     },
#     {
#         "id": "LIST",
#         "input": True,
#         "output": True,
#         "example": "seq\nseq1\nseq2",
#     },
#     {
#         "id": "NEWICK",
#         "input": True,
#         "output": True,
#         "example": (
#             "((A:0.1,B:0.1)100:0.2,(C:0.1,D:0.1)100:0.2);\n"
#             "((A:0.2,B:0.2)95:0.3,(C:0.2,D:0.2)95:0.3);\n"
#             "((A:0.3,C:0.3)90:0.4,(B:0.3,D:0.3)90:0.4);"
#         ),
#     },
# ]


TYPE_DEFINITIONS = [
    {"id": line.strip()}
    for line in subprocess.check_output(
        [VALIDATOR_PATH, "list"],
        text=True
    ).splitlines()
    if line.strip()
]

# NOTE: ask how we should handle this input/output thing

def get_allowed_input_types():
    return list(dict.fromkeys(
        ["TEXT", "BINARY"] + [type_def["id"] for type_def in TYPE_DEFINITIONS]
    ))


def get_allowed_output_types():
    return list(dict.fromkeys(
        ["TEXT", "BINARY"] + [type_def["id"] for type_def in TYPE_DEFINITIONS]
    ))


def get_example_inputs():
    """Maps each type with an example to it: str for text types, bytes for binary ones."""
    examples = {}
    for type_def in TYPE_DEFINITIONS:
        # TODO: deal with binary types
        examples[type_def["id"]] = subprocess.check_output([VALIDATOR_PATH, "example", type_def["id"]], text=not is_binary_type(type_def["id"]))
        # if "example" in type_def:
        #     examples[type_def["id"]] = type_def["example"]
        # elif "example_file" in type_def:
        #     examples[type_def["id"]] = (EXAMPLES_DIR / type_def["example_file"]).read_bytes()
    return examples

# TODO test this
def is_binary_type(type_id):
    if (type_id == "TEXT"):
        return False
    elif (type_id == "BINARY"):
        return True
    
    result = subprocess.check_output([VALIDATOR_PATH, "type", type_id], text=True)
    if (result == "BINARY"): 
        return True
    else: 
        return False

def detect_data_type(data, expected=[]):
    detected_types = subprocess.check_output([VALIDATOR_PATH, "validate"], input=data, text=True).splitlines()

    for t in detected_types:
        if t in expected:
            return t
    
    if len(detected_types) > 0:
        return detected_types[0]
    else:
        return "UNKNOWN"
    
    # if not isinstance(data, str):
    #     return 'UNKNOWN'
    
    # # First check types in expected list
    # for type_info in ALL_TYPES:
    #     if type_info['type'] in expected and type_info['validator'](data):
    #         return type_info['type']

    # # Then check remaining types
    # for type_info in ALL_TYPES:
    #     if type_info['type'] == 'TEXT': continue
    #     if type_info['type'] not in expected and type_info['validator'](data):
    #         return type_info['type']

    # return 'UNKNOWN' if data else None
